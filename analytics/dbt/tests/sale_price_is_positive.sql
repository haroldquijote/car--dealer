select sale_id, sale_price
from {{ ref('stg_sales') }}
where sale_price <= 0
