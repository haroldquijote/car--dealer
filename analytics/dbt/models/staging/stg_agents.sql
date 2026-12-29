select agent_id, manager_id, trim(agent_name) as agent_name, is_active
from {{ source('raw', 'agents') }}
