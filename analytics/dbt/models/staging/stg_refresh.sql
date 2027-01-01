-- One row: the dealership's time zone, and the month of this refresh in that time zone.
select
    time_zone,
    strftime(timezone(time_zone, timezone('UTC', refreshed_at)), '%Y-%m') as refresh_month
from {{ source('raw', 'refresh') }}
