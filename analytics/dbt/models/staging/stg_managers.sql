select manager_id, trim(manager_name) as manager_name
from {{ source('raw', 'managers') }}
