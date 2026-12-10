-- Reporting queries run by the storefront's admin screen (demonstration only).

-- name: LowStock
SELECT p.sku, p.name, i.on_hand - i.reserved AS available
FROM products p
JOIN inventory i ON i.product_id = p.id
WHERE i.on_hand - i.reserved < $1
ORDER BY available;

-- name: BestSellers
SELECT oi.product_sku, SUM(oi.quantity) AS units
FROM order_items oi
JOIN orders o ON o.id = oi.order_id
WHERE o.status = 'paid'
GROUP BY oi.product_sku
ORDER BY units DESC
LIMIT 20;
