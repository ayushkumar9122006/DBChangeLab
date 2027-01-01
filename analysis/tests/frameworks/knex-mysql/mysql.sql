-- knex 3.3.0
-- file: 20240201000001_create_parcels.js
create table `depots` (`id` int unsigned not null auto_increment primary key, `code` varchar(10) not null);
create table `parcels` (`id` bigint unsigned not null auto_increment primary key, `depot_id` int unsigned not null, `sent` boolean default '0', `weight` decimal(8, 3), `volume` double, `height` float(8, 2), `tracking` char(36), `label` text, `history` longtext, `raw` json, `due` datetime, `photo` blob, `seen` timestamp null, `kind` smallint, `zone` tinyint);
alter table `parcels` add `note` varchar(255) not null default '';
alter table `parcels` modify `label` text not null;
alter table `parcels` drop `volume`;
