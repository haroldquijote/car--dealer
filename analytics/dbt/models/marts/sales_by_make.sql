select
    make,
    count(*) as units_sold,
    round(sum(sale_price), 2) as revenue,
    round(avg(sale_price), 2) as avg_sale_price
from {{ ref('sales') }}
group by make
order by revenue desc, make
