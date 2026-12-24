"""Contract definitions, their versions, and stored runs."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.models import ContractRun, DataContract, DataContractVersion
from app.contracts.schemas import ContractIn, VersionIn
from app.core.errors import Conflict, NotFound
from app.jobs.service import utcnow

MAX_CONTRACTS = 100


def _version(row: DataContractVersion) -> dict[str, Any]:
    return {
        "version": row.version,
        "severity": row.severity,
        "description": row.description,
        "rule": row.rule,
        "created_at": row.created_at,
    }


def _out(contract: DataContract, current: DataContractVersion) -> dict[str, Any]:
    return {
        "id": contract.id,
        "name": contract.name,
        "table": contract.table_name,
        "archived": contract.archived_at is not None,
        "current": _version(current),
    }


async def current_versions(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, *, archived: bool = False
) -> list[tuple[DataContract, DataContractVersion]]:
    stmt = (
        select(DataContract, DataContractVersion)
        .join(
            DataContractVersion,
            (DataContractVersion.contract_id == DataContract.id)
            & (DataContractVersion.version == DataContract.current_version),
        )
        .where(DataContract.org_id == org_id, DataContract.project_id == project_id)
        .order_by(DataContract.name, DataContract.id)
    )
    if not archived:
        stmt = stmt.where(DataContract.archived_at.is_(None))
    return [(c, v) for c, v in (await db.execute(stmt)).all()]


async def list_contracts(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, *, archived: bool
) -> list[dict[str, Any]]:
    rows = await current_versions(db, org_id, project_id, archived=archived)
    return [_out(c, v) for c, v in rows]


async def _contract(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, contract_id: uuid.UUID
) -> DataContract:
    row = await db.scalar(
        select(DataContract)
        .where(
            DataContract.id == contract_id,
            DataContract.org_id == org_id,
            DataContract.project_id == project_id,
        )
        .with_for_update()
    )
    if row is None:
        raise NotFound("Contract not found.")
    return row


async def detail(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, contract_id: uuid.UUID
) -> dict[str, Any]:
    contract = await db.scalar(
        select(DataContract).where(
            DataContract.id == contract_id,
            DataContract.org_id == org_id,
            DataContract.project_id == project_id,
        )
    )
    if contract is None:
        raise NotFound("Contract not found.")
    versions = list(
        await db.scalars(
            select(DataContractVersion)
            .where(DataContractVersion.contract_id == contract.id)
            .order_by(DataContractVersion.version.desc())
        )
    )
    current = next(v for v in versions if v.version == contract.current_version)
    return {**_out(contract, current), "versions": [_version(v) for v in versions]}


async def _add_version(
    db: AsyncSession, contract: DataContract, body: VersionIn, user_id: uuid.UUID
) -> DataContractVersion:
    row = DataContractVersion(
        org_id=contract.org_id, contract_id=contract.id, version=contract.current_version,
        severity=body.severity, description=body.description,
        rule=body.rule.model_dump(mode="json"), created_by=user_id,
    )  # fmt: skip
    db.add(row)
    await db.flush()
    return row


async def create(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, user_id: uuid.UUID,
    body: ContractIn,
) -> uuid.UUID:  # fmt: skip
    if len(await current_versions(db, org_id, project_id)) >= MAX_CONTRACTS:
        raise Conflict(f"A project can have {MAX_CONTRACTS} active contracts.")
    contract = DataContract(
        org_id=org_id, project_id=project_id, name=body.name, table_name=body.table,
        current_version=1, created_by=user_id,
    )  # fmt: skip
    try:
        async with db.begin_nested():
            db.add(contract)
            await db.flush()
    except IntegrityError:
        raise Conflict("A contract with this name already exists in the project.") from None
    await _add_version(db, contract, body, user_id)
    return contract.id


async def revise(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, user_id: uuid.UUID,
    contract_id: uuid.UUID, body: VersionIn,
) -> None:  # fmt: skip
    contract = await _contract(db, org_id, project_id, contract_id)
    if contract.archived_at is not None:
        raise Conflict("The contract is archived.")
    contract.current_version += 1
    await db.flush()
    await _add_version(db, contract, body, user_id)


async def archive(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, contract_id: uuid.UUID
) -> None:
    contract = await _contract(db, org_id, project_id, contract_id)
    contract.archived_at = contract.archived_at or utcnow()
    await db.flush()


async def list_runs(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, *, limit: int,
    cursor: uuid.UUID | None,
) -> tuple[list[ContractRun], uuid.UUID | None]:  # fmt: skip
    stmt = select(ContractRun).where(
        ContractRun.org_id == org_id, ContractRun.project_id == project_id
    )
    if cursor is not None:
        stmt = stmt.where(ContractRun.id < cursor)
    rows = list((await db.scalars(stmt.order_by(ContractRun.id.desc()).limit(limit + 1))).all())
    return rows[:limit], (rows[limit - 1].id if len(rows) > limit else None)


async def get_run(
    db: AsyncSession, org_id: uuid.UUID, project_id: uuid.UUID, run_id: uuid.UUID
) -> ContractRun:
    row = await db.scalar(
        select(ContractRun).where(
            ContractRun.id == run_id,
            ContractRun.org_id == org_id,
            ContractRun.project_id == project_id,
        )
    )
    if row is None:
        raise NotFound("Contract run not found.")
    return row
