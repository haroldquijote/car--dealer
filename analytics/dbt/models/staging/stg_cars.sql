select
    car_id,
    vin,
    trim(make) as make,
    trim(model) as model,
    year,
    trim(color) as color,
    list_price,
    status
from {{ source('raw', 'cars') }}
