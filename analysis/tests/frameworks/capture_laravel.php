<?php
// Runs the migrations of a folder with the real Laravel database package and records the SQL
// it sends. In an empty folder: composer require illuminate/database illuminate/events
//   DB_DRIVER=pgsql DB_HOST=127.0.0.1 DB_NAME=... DB_USER=... DB_PASSWORD=... \
//     php capture_laravel.php /path/to/vendor/autoload.php laravel > laravel/postgresql.sql
// Use an empty, disposable database.
require $argv[1];

use Illuminate\Container\Container;
use Illuminate\Database\Capsule\Manager;
use Illuminate\Events\Dispatcher;
use Illuminate\Support\Facades\Facade;

$capsule = new Manager;
$capsule->addConnection([
    'driver' => getenv('DB_DRIVER'), 'host' => getenv('DB_HOST'), 'database' => getenv('DB_NAME'),
    'username' => getenv('DB_USER'), 'password' => getenv('DB_PASSWORD'),
    'port' => getenv('DB_PORT') ?: (getenv('DB_DRIVER') === 'pgsql' ? 5432 : 3306),
    'charset' => getenv('DB_DRIVER') === 'pgsql' ? 'utf8' : 'utf8mb4',
]);
$capsule->setEventDispatcher(new Dispatcher(new Container));
$container = $capsule->getContainer();
$container->instance('db', $capsule->getDatabaseManager());
$container->bind('db.schema', fn () => $capsule->getConnection()->getSchemaBuilder());
Facade::setFacadeApplication($container);

$version = Composer\InstalledVersions::getPrettyVersion('illuminate/database');
echo "-- illuminate/database $version\n";
$capsule->getConnection()->listen(function ($query) {
    if (! preg_match('/^\s*(select|show)\b/i', $query->sql)) {
        echo rtrim($query->sql, ';'), ";\n";
    }
});
foreach (glob($argv[2].'/*.php') as $file) {
    echo '-- file: ', basename($file), "\n";
    (require realpath($file))->up();
}
