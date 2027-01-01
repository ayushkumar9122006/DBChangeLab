-- sequelize 6.37.8
-- file: 20240201000001-create-parcels.js
CREATE TABLE IF NOT EXISTS `Parcels` (`id` INTEGER NOT NULL auto_increment , `code` VARCHAR(10) NOT NULL, PRIMARY KEY (`id`)) ENGINE=InnoDB;
ALTER TABLE `Parcels` ADD `sent` TINYINT(1) DEFAULT false;
ALTER TABLE `Parcels` ADD `tracking` CHAR(36) BINARY;
ALTER TABLE `Parcels` ADD `weight` DOUBLE PRECISION;
ALTER TABLE `Parcels` ADD `height` FLOAT;
ALTER TABLE `Parcels` ADD `due` DATETIME;
ALTER TABLE `Parcels` ADD `label` TEXT;
ALTER TABLE `Parcels` ADD `raw` JSON;
ALTER TABLE `Parcels` ADD `photo` BLOB;
ALTER TABLE `Parcels` ADD `depot` INTEGER UNSIGNED;
ALTER TABLE `Parcels` ADD `kind` SMALLINT;
ALTER TABLE `Parcels` CHANGE `code` `code` VARCHAR(30) NOT NULL;
ALTER TABLE `Parcels` ADD UNIQUE INDEX `parcels_code_due` (`code`, `due`);
ALTER TABLE `Parcels` DROP `raw`;
