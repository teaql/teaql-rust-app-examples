ALTER TABLE customer_order_data ADD COLUMN delivery_note TEXT;
UPDATE customer_order_data SET delivery_note = 'Call receiving on arrival';
