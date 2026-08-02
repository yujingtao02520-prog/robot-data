CREATE TABLE `report_snapshots` (
	`id` text PRIMARY KEY NOT NULL,
	`generated_at` text NOT NULL,
	`received_at` text NOT NULL,
	`payload` text NOT NULL
);
