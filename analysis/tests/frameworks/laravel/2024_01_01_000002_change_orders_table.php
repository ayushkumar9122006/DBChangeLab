<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\DB;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    public function up(): void
    {
        Schema::table('orders', function (Blueprint $table) {
            $table->char('currency', 3)->default('EUR');
            $table->double('weight')->nullable();
            $table->dateTime('placed_at')->nullable();
            $table->timestamp('paid_at', 3)->useCurrent();
            $table->timestampTz('sent_at')->nullable();
            $table->unsignedBigInteger('coupon_id')->nullable();
            $table->boolean('gift')->default(false);
            $table->jsonb('extra')->default(DB::raw("'{}'::jsonb"));
            $table->uuid('token')->default(DB::raw('gen_random_uuid()'));
            $table->tinyInteger('rank')->default(0);
            $table->mediumText('body')->nullable();
            $table->float('score')->nullable();
            $table->ipAddress('ip')->nullable();
            $table->longText('html')->nullable();
            $table->binary('raw')->nullable();
            $table->time('at')->nullable();
            $table->date('day')->nullable();
            $table->ulid('code')->nullable();
            $table->nullableMorphs('owner');
        });

        Schema::table('orders', function (Blueprint $table) {
            $table->foreignId('agent_id')->nullable()->constrained('customers')->nullOnDelete();
            $table->foreign('coupon_id')->references('id')->on('customers');
            $table->renameColumn('note', 'remark');
            $table->dropColumn(['weight', 'gift']);
            $table->dropColumn('placed_at');
            $table->dropIndex('orders_by_status');
            $table->dropIndex(['status']);
            $table->dropUnique(['customer_id', 'note']);
            $table->index('currency');
        });

        DB::statement("UPDATE orders SET remark = '' WHERE remark IS NULL");
        DB::table('orders')->where('total', 0)->delete();
        DB::table('orders')->update(['status' => 'open']);
    }
};
