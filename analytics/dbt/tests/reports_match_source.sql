-- Any row returned means a report disagrees with the app database.
with reports (report, sales_count, revenue) as (
    select 'sales', count(*), sum(cast(sale_price as decimal(18, 2)))
    from {{ ref('sales') }}
    union all
    select 'monthly_sales', sum(units_sold), sum(cast(revenue as decimal(18, 2)))
    from {{ ref('monthly_sales') }}
    union all
    select 'sales_by_make', sum(units_sold), sum(cast(revenue as decimal(18, 2)))
    from {{ ref('sales_by_make') }}
    union all
    select 'agent_performance', sum(sales_count), sum(cast(revenue as decimal(18, 2)))
    from {{ ref('agent_performance') }}
)

select r.report, r.sales_count, r.revenue
from reports as r
cross join {{ source('raw', 'source_totals') }} as t
where coalesce(r.sales_count, 0) <> t.sales_count
   or coalesce(r.revenue, 0) <> t.revenue
union all
select 'inventory_summary', sum(i.units), null
from {{ ref('inventory_summary') }} as i
cross join {{ source('raw', 'source_totals') }} as t
group by t.car_count
having sum(i.units) <> t.car_count
