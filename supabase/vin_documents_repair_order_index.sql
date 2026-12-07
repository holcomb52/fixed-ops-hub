-- Optional index for repair order number lookups.
-- Run once in the Supabase SQL Editor. Safe to run again.
--
-- The app does not require this index. Search still works without it: the
-- store reads vin and repair_order_number and matches the typed text itself
-- (exact or contains, case-insensitive). This index does not change the table
-- and does not delete anything.
--
-- A plain btree index helps equality and sorting on repair_order_number.
-- A contains search ("580" inside "580317") still reads the column.

create index if not exists vin_documents_repair_order_number_idx
    on public.vin_documents (repair_order_number);
