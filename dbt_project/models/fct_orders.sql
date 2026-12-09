select
    cast(order_id as integer) as order_id,
    cast(customer_id as integer) as customer_id,
    cast(order_date as date) as order_date,
    product,
    cast(quantity as integer) as quantity,
    cast(amount_usd as double) as amount_usd,
    status
from {{ ref('raw_orders') }}
