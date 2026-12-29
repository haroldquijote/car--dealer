select
    sold_month,
    count(*) as units_sold,
    round(sum(sale_price), 2) as revenue,
    round(avg(sale_price), 2) as avg_sale_price,
    round(avg(discount_pct), 2) as avg_discount_pct
from {{ ref('sales') }}
group by sold_month
order by sold_month
