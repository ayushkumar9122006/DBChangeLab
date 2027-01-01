<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    public function up(): void
    {
        Schema::create('customers', function (Blueprint $table) {
            $table->id();
            $table->string('email')->unique();
            $table->rememberToken();
            $table->timestamps();
        });

        Schema::create('orders', function (Blueprint $table) {
            $table->uuid('id')->primary();
            $table->foreignId('customer_id')->constrained()->cascadeOnDelete();
            $table->decimal('total', 12, 2)->default(0);
            $table->string('status', 20)->index();
            $table->text('note')->nullable();
            $table->morphs('subject');
            $table->softDeletes();
            $table->index(['status', 'total'], 'orders_by_status');
            $table->unique(['customer_id', 'note']);
        });
    }

    public function down(): void
    {
        Schema::dropIfExists('orders');
    }
};
