use order_contract_replay_core::teaql_core::Entity as _;
use order_contract_replay_core::{
    service_runtime_from_pool, AuditedSave, CustomerOrder, TeaqlRuntime, Q,
};
use rusqlite::trace::{TraceEvent, TraceEventCodes};
use std::sync::{Arc, Mutex};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

const ORDER_NUMBER: &str = "PO-42";
const FIXTURE_NOTE: &str = "Use the north loading dock";
const EDITED_NOTE: &str = "Use the west loading dock";
const PURPOSE: &str = "Track a receiving instruction for a purchase order";

#[tokio::main]
async fn main() -> Result<()> {
    let args = std::env::args().skip(1).collect::<Vec<_>>();
    let [action, database] = args.as_slice() else {
        return Err("usage: order-contract-replay-app <seed|read|edit> <sqlite-file>".into());
    };
    let mut connection = rusqlite::Connection::open(database)?;
    connection.trace_v2(TraceEventCodes::SQLITE_TRACE_STMT, Some(report_query))?;
    let context = service_runtime_from_pool(Arc::new(Mutex::new(connection))).await?;
    match action.as_str() {
        "seed" => {
            context.ensure_schema().await?;
            let platform = Q::commerce_platforms()
                .with_id_is(1_u64)
                .comment("Load the generated fixture platform")
                .purpose(PURPOSE)
                .execute_for_one(&context)
                .await?
                .ok_or("missing platform")?;
            let mut order = Q::customer_orders()
                .comment("Prepare the purchase order")
                .purpose(PURPOSE)
                .new_entity(&context)?;
            order
                .update_commerce_platform_id(platform.id())
                .update_order_number(ORDER_NUMBER);
            update_note(&mut order, FIXTURE_NOTE);
            order
                .audit_as("Record the initial receiving instruction")
                .save(&context)
                .await?;
            read_order(&context).await?;
        }
        "read" => {
            read_order(&context).await?;
        }
        "edit" => {
            let mut order = read_order(&context).await?;
            let mut stale = read_order(&context).await?;
            update_note(&mut order, EDITED_NOTE);
            order
                .audit_as("Change the receiving dock")
                .save(&context)
                .await?;
            update_note(&mut stale, "Use the old dock");
            match stale
                .audit_as("Reject a stale receiving instruction")
                .save(&context)
                .await
            {
                Err(error) if format!("{error:?}").contains("OptimisticLockConflict") => {
                    println!("stale version rejected");
                }
                other => {
                    return Err(format!("expected optimistic-lock conflict, got {other:?}").into())
                }
            }
            read_order(&context).await?;
        }
        _ => return Err("use seed, read, or edit".into()),
    }
    Ok(())
}

async fn read_order(context: &impl TeaqlRuntime) -> Result<CustomerOrder> {
    let order = Q::customer_orders()
        .with_order_number_is(ORDER_NUMBER)
        .comment("Load the order by its business number")
        .purpose(PURPOSE)
        .execute_for_one(context)
        .await?
        .ok_or("missing purchase order")?;
    println!(
        "order={} note={}",
        order.order_number(),
        note(&order).ok_or("missing receiving instruction")?
    );
    Ok(order)
}

fn note(order: &CustomerOrder) -> Option<String> {
    order.order_note()
}

fn update_note(order: &mut CustomerOrder, value: &str) {
    order.update_order_note(value);
}

fn report_query(event: TraceEvent<'_>) {
    if let TraceEvent::Stmt(statement, _) = event {
        let sql = statement.sql();
        if sql.contains("customer_order_data") {
            println!(
                "SQL {}",
                sql.split_whitespace().collect::<Vec<_>>().join(" ")
            );
        }
    }
}
