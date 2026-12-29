select sale_id, car_id, customer_id, agent_id, sale_price, sold_at
from {{ source('raw', 'sales') }}
