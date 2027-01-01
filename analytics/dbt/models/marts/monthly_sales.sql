-- Every month from the first sale to the month of the refresh, with zeros where nothing sold.
-- Averages stay empty for those months, because there is nothing to average.
with bounds as (
    select
        min(s.sold_month) as first_month,
        -- A sale recorded while the refresh starts can fall in the month after it.
        greatest(max(s.sold_month), max(r.refresh_month)) as last_month
    from {{ ref('sales') }} as s
    cross join {{ ref('stg_refresh') }} as r
),

months as (
    select strftime(unnest(generate_series(
        cast(first_month || '-01' as date), cast(last_month || '-01' as date), interval 1 month
    )), '%Y-%m') as sold_month
    from bounds
)

select
    m.sold_month,
    count(s.sale_id) as units_sold,
    round(coalesce(sum(s.sale_price), 0), 2) as revenue,
    round(avg(s.sale_price), 2) as avg_sale_price,
    round(avg(s.discount_pct), 2) as avg_discount_pct
from months as m
left join {{ ref('sales') }} as s on s.sold_month = m.sold_month
group by m.sold_month
order by m.sold_month
