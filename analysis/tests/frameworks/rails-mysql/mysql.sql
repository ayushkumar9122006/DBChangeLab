-- Active Record 7.2.2
-- file: 20240201000001_create_parcels.rb
CREATE TABLE `parcels` (`id` bigint NOT NULL AUTO_INCREMENT PRIMARY KEY, `label` varchar(255), `depot_id` bigint, INDEX `index_parcels_on_depot_id` (`depot_id`));
ALTER TABLE `parcels` ADD `name` varchar(255) DEFAULT '' NOT NULL;
ALTER TABLE `parcels` ADD `body` text;
ALTER TABLE `parcels` ADD `small` smallint;
ALTER TABLE `parcels` ADD `tiny` tinyint;
ALTER TABLE `parcels` ADD `big` bigint unsigned;
ALTER TABLE `parcels` ADD `price` decimal(8,3);
ALTER TABLE `parcels` ADD `plain` decimal;
ALTER TABLE `parcels` ADD `weight` float(24);
ALTER TABLE `parcels` ADD `sent_at` datetime(6);
ALTER TABLE `parcels` ADD `day` date;
ALTER TABLE `parcels` ADD `raw` blob;
ALTER TABLE `parcels` ADD `extra` json;
ALTER TABLE `parcels` ADD `open` tinyint(1) DEFAULT TRUE;
CREATE INDEX `index_parcels_on_name` ON `parcels` (`name`) ALGORITHM = INPLACE;
ALTER TABLE `parcels` RENAME INDEX `index_parcels_on_name` TO `parcels_by_name`;
DROP INDEX `parcels_by_name` ON `parcels`;
ALTER TABLE `parcels` DROP COLUMN `raw`;
