-- One row per sale. Left joins keep broken references visible to the tests.
-- sold_at is UTC. sold_date and sold_month use the dealership's time zone.
with local_sales as (
    select s.*, timezone(r.time_zone, timezone('UTC', s.sold_at)) as sold_at_local
    from {{ ref('stg_sales') }} as s
    cross join {{ ref('stg_refresh') }} as r
)

select
    s.sale_id,
    strftime(s.sold_at, '%Y-%m-%d %H:%M:%S') as sold_at,
    strftime(s.sold_at_local, '%Y-%m-%d') as sold_date,
    strftime(s.sold_at_local, '%Y-%m') as sold_month,
    s.car_id,
    c.vin,
    c.make,
    c.model,
    c.year,
    c.color,
    cast(c.list_price as double) as list_price,
    cast(s.sale_price as double) as sale_price,
    cast(c.list_price - s.sale_price as double) as discount_amount,
    cast(
        coalesce(round((c.list_price - s.sale_price) / nullif(c.list_price, 0) * 100, 2), 0)
        as double
    ) as discount_pct,
    s.customer_id,
    cu.customer_name,
    s.agent_id,
    a.agent_name,
    a.manager_id,
    m.manager_name
from local_sales as s
left join {{ ref('stg_cars') }} as c on c.car_id = s.car_id
left join {{ ref('stg_customers') }} as cu on cu.customer_id = s.customer_id
left join {{ ref('stg_agents') }} as a on a.agent_id = s.agent_id
left join {{ ref('stg_managers') }} as m on m.manager_id = a.manager_id
order by s.sold_at, s.sale_id
