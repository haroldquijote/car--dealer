-- Every status appears, even with no cars. A new status fails the test on stg_cars.status.
with statuses (status, status_label) as (
    values ('available', 'Available'), ('reserved', 'Reserved'), ('sold', 'Sold')
)

select
    s.status,
    s.status_label,
    count(c.car_id) as units,
    cast(coalesce(sum(c.list_price), 0) as double) as total_value
from statuses as s
left join {{ ref('stg_cars') }} as c on c.status = s.status
group by s.status, s.status_label
order by s.status
