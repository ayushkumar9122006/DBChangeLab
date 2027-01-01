<?php

use Illuminate\Database\Migrations\Migration;
use Illuminate\Database\Schema\Blueprint;
use Illuminate\Support\Facades\Schema;

return new class extends Migration
{
    public function up(): void
    {
        Schema::create('depots', function (Blueprint $table) {
            $table->id();
            $table->string('name');
        });

        Schema::table('depots', function (Blueprint $table) {
            $table->char('currency', 3)->default('EUR');
            $table->double('width')->nullable();
            $table->dateTime('placed_at')->nullable();
            $table->dateTime('taken_at', 6)->nullable();
            $table->timestamp('paid_at')->nullable();
            $table->unsignedBigInteger('coupon_id')->nullable();
            $table->unsignedInteger('visits')->default(0);
            $table->boolean('gift')->default(false);
            $table->jsonb('extra')->nullable();
            $table->uuid('token')->nullable();
            $table->tinyInteger('rank')->default(0);
            $table->mediumInteger('steps')->default(0);
            $table->mediumText('body')->nullable();
            $table->float('score')->nullable();
            $table->ipAddress('ip')->nullable();
            $table->longText('html')->nullable();
            $table->binary('raw')->nullable();
            $table->year('since')->nullable();
            $table->timestamps();
            $table->foreignId('parent_id')->nullable()->constrained('depots');
            $table->index('currency');
            $table->unique(['name', 'currency']);
        });
        Schema::table('depots', function (Blueprint $table) {
            $table->dropForeign(['parent_id']);
            $table->dropIndex(['currency']);
            $table->renameColumn('name', 'title');
            $table->dropColumn(['raw', 'since']);
        });
    }
};
