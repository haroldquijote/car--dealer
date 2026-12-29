select customer_id, agent_id, trim(customer_name) as customer_name
from {{ source('raw', 'customers') }}
