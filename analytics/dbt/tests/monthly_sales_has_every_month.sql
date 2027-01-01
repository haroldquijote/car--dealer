-- Any row returned is a month with no month right after it, before the month of the refresh.
select m.sold_month
from {{ ref('monthly_sales') }} as m
cross join {{ ref('stg_refresh') }} as r
left join {{ ref('monthly_sales') }} as following
    on following.sold_month
        = strftime(cast(m.sold_month || '-01' as date) + interval 1 month, '%Y-%m')
where following.sold_month is null
    and m.sold_month < greatest(
        r.refresh_month, (select max(sold_month) from {{ ref('monthly_sales') }})
    )
