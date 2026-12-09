-- Genie-facing customer dimension: no names or emails, so nothing personal can be asked for.
select
    cast(customer_id as integer) as customer_id,
    segment,
    region,
    cast(signup_date as date) as signup_date
from {{ ref('raw_customers') }}
