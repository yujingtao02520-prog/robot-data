import { sqliteTable, text } from "drizzle-orm/sqlite-core";

export const reportSnapshots = sqliteTable("report_snapshots", {
  id: text("id").primaryKey(),
  generatedAt: text("generated_at").notNull(),
  receivedAt: text("received_at").notNull(),
  payload: text("payload").notNull(),
});
