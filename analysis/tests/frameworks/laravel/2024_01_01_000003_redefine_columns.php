<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    public function up(): void
    {
        Schema::table('orders', function (Blueprint $table) {
            $table->string('status', 40)->nullable()->default('new')->change();
            $table->string('currency', 10)->change();
            $table->dropForeign(['coupon_id']);
            $table->dropConstrainedForeignId('agent_id');
            $table->dropMorphs('owner');
            $table->dropSoftDeletes();
            $table->renameIndex('orders_currency_index', 'orders_by_currency');
        });

        Schema::table('customers', function (Blueprint $table) {
            $table->dropTimestamps();
            $table->dropRememberToken();
            $table->timestamps(6);
        });

        Schema::rename('customers', 'clients');
        Schema::dropIfExists('sessions');
        Schema::drop('orders');
    }
};
