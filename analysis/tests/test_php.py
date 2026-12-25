"""PHP: a Laravel application, a Symfony application with Doctrine, and plain PHP."""

from pathlib import Path

from dbchangelab_analysis import ScanResult

from .helpers import calls, component_names, facts, scan, summary

LARAVEL = {
    "composer.json": """
        {"require": {"php": "^8.2", "laravel/framework": "^11.0", "ext-pdo_pgsql": "*",
                     "monolog/monolog": "^3"}}
    """,
    "app/Models/Order.php": """
        <?php
        namespace App\\Models;

        use Illuminate\\Database\\Eloquent\\Model;

        class Order extends Model
        {
            public function lines() { return $this->hasMany(Line::class); }

            public function pay(): void
            {
                $this->update(['status' => 'paid']);
            }
        }
    """,
    "app/Models/Customer.php": """
        <?php
        namespace App\\Models;

        use Illuminate\\Database\\Eloquent\\Model;

        class Customer extends Model
        {
            protected $table = 'crm.customers';
        }
    """,
    "app/Http/Controllers/OrderController.php": """
        <?php
        namespace App\\Http\\Controllers;

        use App\\Jobs\\SendReceipt;
        use App\\Models\\{Customer, Order};
        use App\\Services\\Ledger;
        use Illuminate\\Support\\Facades\\DB;
        use Illuminate\\Support\\Facades\\Redis;

        class OrderController extends Controller
        {
            public function __construct(private Ledger $ledger) {}

            public function index()
            {
                return Order::with('lines')->where('open', 1)->paginate();
            }

            public function pay(Order $order, int $id)
            {
                $order->lines()->delete();
                $order->pay();
                $customer = Customer::findOrFail($id);
                $customer->name = 'x';
                $customer->save();
                DB::table('payments as p')->join('banks', 'a', '=', 'b')->update(['x' => 1]);
                DB::select("SELECT * FROM invoices WHERE id = {$id}");
                Redis::set("order:$id", 1);
                $this->ledger->book($id);
                SendReceipt::dispatch($order);
            }

            public function __invoke() { Order::query()->where('x', 1)->delete(); }
        }
    """,
    "app/Services/Ledger.php": """
        <?php
        namespace App\\Services;

        class Ledger
        {
            private const TABLE = 'ledger';

            public function __construct(private readonly \\PDO $pdo) {}

            public function book(int $id): void
            {
                $sql = 'INSERT INTO ' . self::TABLE . ' (order_id) VALUES (?)';
                $this->pdo->prepare($sql)->execute([$id]);
                $this->check();
            }

            private function check(): void
            {
                $this->pdo->query(<<<SQL
                    SELECT count(*)
                    FROM ledger_checks
                    SQL);
            }
        }
    """,
    "app/Jobs/SendReceipt.php": """
        <?php
        namespace App\\Jobs;

        use Illuminate\\Contracts\\Queue\\ShouldQueue;
        use Illuminate\\Support\\Facades\\DB;

        class SendReceipt implements ShouldQueue
        {
            public function handle(): void
            {
                DB::table('receipts')->insert(['a' => 1]);
            }
        }
    """,
    "routes/api.php": """
        <?php
        use App\\Http\\Controllers\\OrderController;
        use Illuminate\\Support\\Facades\\Route;

        Route::middleware('auth')->prefix('v1')->group(function () {
            Route::post('/orders/{order}/pay', [OrderController::class, 'pay']);
            Route::apiResource('orders', OrderController::class)->only(['index', 'show']);
        });
        Route::group(['prefix' => 'admin'], function () {
            Route::delete('purge', OrderController::class);
            Route::match(['get', 'post'], 'x', fn () => 1);
        });
    """,
    "database/migrations/2024_01_01_000000_create_orders_table.php": """
        <?php
        use Illuminate\\Database\\Migrations\\Migration;
        use Illuminate\\Database\\Schema\\Blueprint;
        use Illuminate\\Support\\Facades\\Schema;

        return new class extends Migration
        {
            public function up(): void
            {
                Schema::create('orders', function (Blueprint $table) {
                    $table->id();
                    $table->string('status')->default('open');
                    $table->index('status');
                });
            }
        };
    """,
}

SYMFONY = {
    "src/Entity/Product.php": """
        <?php
        namespace App\\Entity;

        use Doctrine\\ORM\\Mapping as ORM;

        #[ORM\\Entity(repositoryClass: ProductRepository::class)]
        #[ORM\\Table(name: 'products')]
        class Product
        {
            #[ORM\\Id, ORM\\Column]
            private ?int $id = null;
            #[ORM\\Column(name: 'title', length: 255)]
            private string $name;
            #[ORM\\OneToMany(targetEntity: Tag::class)]
            private $tags;
        }
    """,
    "src/Entity/PriceTag.php": """
        <?php
        namespace App\\Entity;

        use Doctrine\\ORM\\Mapping as ORM;

        /**
         * @ORM\\Entity
         */
        class PriceTag
        {
            /** @ORM\\Column(type="integer") */
            private $unitPrice;
        }
    """,
    "src/Repository/ProductRepository.php": """
        <?php
        namespace App\\Repository;

        use App\\Entity\\Product;
        use Doctrine\\Bundle\\DoctrineBundle\\Repository\\ServiceEntityRepository;

        class ProductRepository extends ServiceEntityRepository
        {
            public function __construct(ManagerRegistry $registry)
            {
                parent::__construct($registry, Product::class);
            }

            public function cheap(): array
            {
                return $this->createQueryBuilder('p')->where('p.price < 5')->getQuery()->getResult();
            }

            public function drop(): void
            {
                $this->getEntityManager()->createQuery('DELETE App\\Entity\\PriceTag t')->execute();
            }
        }
    """,
    "src/Controller/ProductController.php": """
        <?php
        namespace App\\Controller;

        use App\\Entity\\{PriceTag, Product};
        use App\\Repository\\ProductRepository;
        use Doctrine\\DBAL\\Connection;
        use Doctrine\\ORM\\EntityManagerInterface;
        use Symfony\\Component\\Routing\\Attribute\\Route;

        #[Route('/products')]
        class ProductController
        {
            #[Route('/{id}', name: 'show', methods: ['GET'])]
            public function show(ProductRepository $products, int $id)
            {
                $products->find($id);
                return $products->cheap();
            }

            #[Route('', methods: ['POST', 'PUT'])]
            public function save(EntityManagerInterface $em, Connection $db)
            {
                $product = new Product();
                $em->persist($product);
                $em->getRepository(PriceTag::class)->findAll();
                $db->executeStatement('DELETE FROM carts');
                $db->insert('audit', ['a' => 1]);
            }
        }
    """,
    "src/Message/Handler.php": """
        <?php
        namespace App\\Message;

        use Symfony\\Component\\Messenger\\Attribute\\AsMessageHandler;

        #[AsMessageHandler]
        class Handler { public function __invoke(Ping $ping) {} }
    """,
    "migrations/Version1.php": """
        <?php
        use Doctrine\\Migrations\\AbstractMigration;

        final class Version1 extends AbstractMigration
        {
            public function up(Schema $schema): void
            {
                $this->addSql('CREATE TABLE products (id INT)');
            }
        }
    """,
}


def _uses(result: ScanResult, symbol: str) -> set[tuple[str, str]]:
    return {(f.target.name, f.operation.value) for f in result.facts if f.location.symbol == symbol}


def test_laravel_data_access(tmp_path: Path) -> None:
    result = scan(tmp_path, LARAVEL)
    assert {f.status.value for f in result.files} == {"analyzed"}
    maps = {(f.target.name, f.certainty.value) for f in facts(result, op="maps")}
    assert maps == {("orders", "inferred"), ("crm.customers", "exact")}
    assert _uses(result, "OrderController.index") == {("orders", "read")}
    assert _uses(result, "OrderController.pay") == {
        ("crm.customers", "read"), ("crm.customers", "write"), ("payments", "write"),
        ("banks", "read"), ("invoices", "read"), ("order:*", "write"),
    }  # fmt: skip
    assert _uses(result, "OrderController.__invoke") == {("orders", "delete")}
    assert _uses(result, "Order.pay") == {("orders", "write")}
    assert _uses(result, "Ledger.book") == {("ledger", "write")}
    assert _uses(result, "Ledger.check") == {("ledger_checks", "read")}
    [create] = facts(result, op="ddl")
    assert (create.target.name, create.target.fields) == ("orders", ["status"])
    manifest = {d.name for d in result.dependencies if d.source == "manifest"}
    assert manifest == {"laravel/framework", "ext-pdo_pgsql"}


def test_laravel_routes_and_calls(tmp_path: Path) -> None:
    result = scan(tmp_path, LARAVEL)
    assert component_names(result, "endpoint") == {
        "POST /v1/orders/{order}/pay", "GET /v1/orders", "GET /v1/orders/{order}",
        "DELETE /admin/purge", "GET|POST /admin/x",
    }  # fmt: skip
    assert component_names(result, "job") == {"SendReceipt"}
    assert len(component_names(result, "migration")) == 1
    found = calls(result)
    assert ("POST /v1/orders/{order}/pay", "OrderController.pay") in found
    assert ("GET /v1/orders", "OrderController.index") in found
    assert ("DELETE /admin/purge", "OrderController.__invoke") in found
    assert ("OrderController.pay", "Ledger.book") in found
    assert ("Ledger.book", "Ledger.check") in found
    assert ("OrderController.pay", "Order.pay") in found
    assert ("OrderController.pay", "SendReceipt") in found


def test_symfony_and_doctrine(tmp_path: Path) -> None:
    result = scan(tmp_path, SYMFONY)
    assert {f.status.value for f in result.files} == {"analyzed"}
    [product] = facts(result, name="products", op="maps")
    assert product.target.fields == ["id", "title"]
    [tag] = facts(result, name="price_tag", op="maps")
    assert (tag.certainty.value, tag.target.fields) == ("inferred", ["unit_price"])
    assert _uses(result, "ProductRepository.cheap") == {("products", "read")}
    assert _uses(result, "ProductRepository.drop") == {("price_tag", "delete")}
    endpoints = {c.id: c.name for c in result.components if c.kind.value == "endpoint"}
    assert set(endpoints.values()) == {"GET /products/{id}", "POST|PUT /products"}
    held = {
        (endpoints.get(f.component_id or ""), f.target.name, f.operation.value)
        for f in result.facts
    }
    assert ("GET /products/{id}", "products", "read") in held
    assert {(n, o) for e, n, o in held if e == "POST|PUT /products"} == {
        ("products", "write"), ("price_tag", "read"), ("carts", "delete"), ("audit", "write"),
    }  # fmt: skip
    assert ("ProductController.show", "ProductRepository.cheap") in calls(result)
    assert component_names(result, "job") == {"Handler"}
    assert facts(result, name="products", op="ddl", certainty="exact")


def test_plain_php(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "index.php": """
                <html><?php
                require 'vendor/autoload.php';
                use MongoDB\\Client;
                $link = mysqli_connect('localhost');
                mysqli_query($link, "UPDATE hits SET n = n + 1 WHERE page = '$page'");
                $client = new Client();
                $client->shop->events->insertOne(['a' => 1]);
                $orders = $client->selectCollection('shop', 'orders');
                $orders->deleteMany([]);
                $rows = $wpdb->get_results("SELECT * FROM {$wpdb->prefix}posts");
                $wpdb->query($wpdb->prepare("DELETE FROM $wpdb->options WHERE option_name = %s", $n));
                $redis = new Redis();
                $redis->get('hits');
                ?></html>
            """,
        },
    )
    assert summary(result) == {
        ("hits", "table", "write", "inferred"),
        ("events", "collection", "write", "exact"),
        ("orders", "collection", "delete", "exact"),
        ("wp_posts", "table", "read", "inferred"),  # the default prefix
        ("wp_options", "table", "delete", "inferred"),
        ("hits", "key_pattern", "read", "exact"),
    }


def test_broken_and_unrelated_php(tmp_path: Path) -> None:
    result = scan(
        tmp_path,
        {
            "broken.php": """
                <?php
                function ok($c) { $c->query("DELETE FROM kept WHERE id = 1"); }
                function broken( { ]] }
            """,
            "Plain.php": """
                <?php
                class Cart extends Model {
                    function go() {
                        $this->items->delete('a');
                        Thing::find(1)->delete();
                        $box = new Box();
                        $box->get('key');
                        $this->select('Select an item to continue');
                    }
                }
            """,
        },
    )
    assert next(f for f in result.files if f.path == "broken.php").status.value == "parse_errors"
    assert summary(result) == {("kept", "table", "delete", "exact")}
