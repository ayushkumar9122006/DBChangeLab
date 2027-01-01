-- typeorm 0.3.31
-- file: 1704067300001-CreateParcels.ts
CREATE TABLE `parcels` (`id` bigint NOT NULL AUTO_INCREMENT, `code` varchar(10) NOT NULL, PRIMARY KEY (`id`)) ENGINE=InnoDB;
ALTER TABLE `parcels` ADD `sent` tinyint NOT NULL DEFAULT 0;
ALTER TABLE `parcels` ADD `due` datetime NULL;
ALTER TABLE `parcels` ADD INDEX `parcels_code` (`code`);
