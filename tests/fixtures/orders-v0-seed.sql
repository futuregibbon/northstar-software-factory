INSERT INTO orders (id, tenant_id, customer_reference, currency, total_minor, created_at) VALUES
    ('10000000-0000-4000-8000-000000000001', 'synthetic-legacy-tenant', 'synthetic-legacy-a', 'GBP', 2550, '2026-11-11T10:00:00.123456+00:00'),
    ('10000000-0000-4000-8000-000000000002', 'synthetic-legacy-tenant', 'synthetic-legacy-b', 'GBP', 0, '2026-11-12T10:00:00.000000+00:00');

INSERT INTO order_items (order_id, line_position, sku, quantity, unit_price_minor) VALUES
    ('10000000-0000-4000-8000-000000000001', 1, 'SYNTH-LEGACY-A', 1, 50),
    ('10000000-0000-4000-8000-000000000001', 0, 'SYNTH-LEGACY-Z', 2, 1250),
    ('10000000-0000-4000-8000-000000000002', 0, 'SYNTH-LEGACY-FREE', 1, 0);
