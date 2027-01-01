"""What a JavaScript or TypeScript module imports from other files and offers to them."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from tree_sitter import Node

from dbchangelab_analysis.parsing import text

FUNCTIONS = ("arrow_function", "function_expression", "function", "method_definition",
             "function_declaration")  # fmt: skip

# (importing file, module as written) -> (path, root of its syntax tree), for local files only
Loader = Callable[[str, str], "tuple[str, Node] | None"]


@dataclass
class Module:
    path: str
    # local name -> (module as written, imported name; None for the module as a whole)
    imports: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    functions: dict[str, Node] = field(default_factory=dict)
    constants: dict[str, Node] = field(default_factory=dict)
    exports: dict[str, str] = field(default_factory=dict)  # offered name -> local name
    reexports: list[str] = field(default_factory=list)  # export * from '...'


def _string(node: Node | None) -> str:
    return text(node).strip("'\"`")


def _local(spec: str) -> bool:
    return spec.startswith(".")


def _required(value: Node | None) -> str | None:
    """The module of ``require('./x')``."""
    if value is None or value.type != "call_expression":
        return None
    if text(value.child_by_field_name("function")) != "require":
        return None
    listed = value.child_by_field_name("arguments")
    spec = _string(listed.named_children[0]) if listed and listed.named_children else ""
    return spec if _local(spec) else None


def _import(module: Module, node: Node) -> None:
    spec = _string(node.child_by_field_name("source"))
    clause = next((c for c in node.named_children if c.type == "import_clause"), None)
    if clause is None or not _local(spec):
        return
    for part in clause.named_children:
        if part.type == "identifier":
            module.imports[text(part)] = (spec, "default")
        elif part.type == "namespace_import" and part.named_children:
            module.imports[text(part.named_children[0])] = (spec, None)
        elif part.type == "named_imports":
            for item in (s for s in part.named_children if s.type == "import_specifier"):
                name = text(item.child_by_field_name("name"))
                alias = item.child_by_field_name("alias")
                module.imports[text(alias) or name] = (spec, name)


def _declaration(module: Module, node: Node) -> list[str]:
    """Record the functions, constants and requires of a declaration; its names."""
    if node.type == "function_declaration":
        name = text(node.child_by_field_name("name"))
        module.functions[name] = node
        return [name]
    names: list[str] = []
    for item in (n for n in node.named_children if n.type == "variable_declarator"):
        target, value = item.child_by_field_name("name"), item.child_by_field_name("value")
        if target is None or value is None:
            continue
        member = None
        if value.type == "member_expression":  # require('./x').helper
            member = text(value.child_by_field_name("property"))
            value = value.child_by_field_name("object")
        if (spec := _required(value)) is not None:
            if target.type == "identifier":
                module.imports[text(target)] = (spec, member)
            elif target.type == "object_pattern":
                for part in target.named_children:
                    if part.type == "shorthand_property_identifier_pattern":
                        module.imports[text(part)] = (spec, text(part))
                    elif part.type == "pair_pattern":
                        key = text(part.child_by_field_name("key"))
                        module.imports[text(part.child_by_field_name("value"))] = (spec, key)
            continue
        name = text(target)
        value = item.child_by_field_name("value")
        assert value is not None
        (module.functions if value.type in FUNCTIONS else module.constants)[name] = value
        names.append(name)
    return names


def _assigned(module: Module, node: Node) -> None:
    """``module.exports = ...`` and ``exports.name = ...``."""
    left = text(node.child_by_field_name("left"))
    right = node.child_by_field_name("right")
    if right is None:
        return
    if left in ("module.exports", "exports"):
        if right.type == "object":
            for item in right.named_children:
                if item.type == "shorthand_property_identifier":
                    module.exports[text(item)] = text(item)
                elif item.type == "pair":
                    key = text(item.child_by_field_name("key")).strip("'\"")
                    value = item.child_by_field_name("value")
                    assert value is not None
                    if value.type in FUNCTIONS:
                        module.functions[key] = value
                        module.exports[key] = key
                    else:
                        module.exports[key] = text(value)
                elif item.type == "method_definition":
                    name = text(item.child_by_field_name("name"))
                    module.functions[name] = item
                    module.exports[name] = name
        elif right.type in FUNCTIONS:
            module.functions["default"] = right
            module.exports["default"] = "default"
        else:
            module.exports["default"] = text(right)
        return
    for prefix in ("module.exports.", "exports."):
        if left.startswith(prefix):
            name = left.removeprefix(prefix)
            if right.type in FUNCTIONS:
                module.functions[name] = right
                module.exports[name] = name
            else:
                module.exports[name] = text(right)


def read_module(path: str, root: Node) -> Module:
    module = Module(path)
    for top in root.named_children:
        if top.type == "import_statement":
            _import(module, top)
        elif top.type in ("lexical_declaration", "variable_declaration", "function_declaration"):
            _declaration(module, top)
        elif top.type == "expression_statement" and top.named_children:
            inner = top.named_children[0]
            if inner.type == "assignment_expression":
                _assigned(module, inner)
        elif top.type == "export_statement":
            _export(module, top)
    return module


def _export(module: Module, node: Node) -> None:
    default = any(c.type == "default" for c in node.children)
    source = node.child_by_field_name("source")
    declaration = node.child_by_field_name("declaration")
    value = node.child_by_field_name("value")
    if declaration is not None:
        names = _declaration(module, declaration)
        for name in names:
            module.exports[name] = name
        if default and names:
            module.exports["default"] = names[0]
    elif value is not None:
        if value.type in FUNCTIONS:
            module.functions["default"] = value
            module.exports["default"] = "default"
        else:
            module.exports["default"] = text(value)
    else:
        clause = next((c for c in node.named_children if c.type == "export_clause"), None)
        spec = _string(source) if source is not None else None
        if clause is None:
            if spec and _local(spec):
                module.reexports.append(spec)
            return
        for item in (s for s in clause.named_children if s.type == "export_specifier"):
            name = text(item.child_by_field_name("name"))
            offered = text(item.child_by_field_name("alias")) or name
            if spec and _local(spec):  # export { a } from './x'
                module.imports[offered] = (spec, name)
            module.exports[offered] = offered if spec else name


class Modules:
    """The local files one migration reaches, read once each."""

    def __init__(self, load: Loader) -> None:
        self.load = load
        self.seen: dict[str, Module] = {}

    def module(self, importer: str, spec: str) -> Module | None:
        found = self.load(importer, spec)
        if found is None:
            return None
        path, root = found
        if path not in self.seen:
            self.seen[path] = read_module(path, root)
        return self.seen[path]

    def export(self, module: Module, name: str, depth: int = 0) -> tuple[Module, str, Node] | None:
        """The file, local name and value behind an export, through re-exports."""
        if depth > 4:
            return None
        local = module.exports.get(name)
        if local is not None:
            if node := module.functions.get(local) or module.constants.get(local):
                return module, local, node
            if local in module.imports:
                spec, imported = module.imports[local]
                inner = self.module(module.path, spec)
                if inner is None or imported is None:
                    return None
                return self.export(inner, imported, depth + 1)
        for spec in module.reexports:
            inner = self.module(module.path, spec)
            if inner is not None and (found := self.export(inner, name, depth + 1)):
                return found
        return None
