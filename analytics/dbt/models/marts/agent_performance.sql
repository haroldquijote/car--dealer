with customer_counts as (
    select agent_id, count(*) as customer_count
    from {{ ref('stg_customers') }}
    group by agent_id
),

sales_totals as (
    select
        agent_id,
        count(*) as sales_count,
        sum(sale_price) as revenue,
        avg(sale_price) as avg_sale_price,
        avg(discount_pct) as avg_discount_pct
    from {{ ref('sales') }}
    group by agent_id
)

select
    a.agent_id,
    a.agent_name,
    m.manager_name,
    a.is_active,
    coalesce(c.customer_count, 0) as customer_count,
    coalesce(s.sales_count, 0) as sales_count,
    round(coalesce(s.revenue, 0), 2) as revenue,
    round(coalesce(s.avg_sale_price, 0), 2) as avg_sale_price,
    round(coalesce(s.avg_discount_pct, 0), 2) as avg_discount_pct
from {{ ref('stg_agents') }} as a
left join {{ ref('stg_managers') }} as m on m.manager_id = a.manager_id
left join customer_counts as c on c.agent_id = a.agent_id
left join sales_totals as s on s.agent_id = a.agent_id
order by revenue desc, a.agent_name
