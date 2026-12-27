import requests

from bots.util import links_footer
from constants.config import API_ENDPOINT
from data_access.addresses import shorten_hash
from monitors.messages.tractor_blueprints.convert_up import cancel_convert_up_str, execute_convert_up_str, publish_convert_up_str
from monitors.messages.tractor_blueprints.sow import cancel_sow_str, execute_sow_str, publish_sow_str
from tools.util import retryable


def _order_label(order, execution=None):
    """The API identifies the Blueprint, not which individual actions ran."""
    if order.get("orderType") is not None:
        return "unknown order"
    labels = [order.get("blueprintType")]
    if execution is not None:
        info = execution.get("orderInfo") or {}
        if (not isinstance(info, dict) or execution.get("blueprintHash") != order["blueprintHash"]
                or info.get("orderType") is not None):
            return "unknown order"
        labels.append(info.get("blueprintType"))
    labels = [label for label in labels if label is not None]
    if labels and all(label == "MOW_PLANT_HARVEST" for label in labels):
        return "Mow, Plant and Harvest order"
    return "unknown order"


def publish_requisition_str(event_log):
    blueprint_hash = f"0x{event_log.args.requisition.blueprintHash.hex()}"
    order = find_tractor_order(blueprint_hash, event_log.blockNumber)
    if order['orderType'] == "SOW":
        event_str = publish_sow_str(order)
    elif order['orderType'] == "CONVERT_UP":
        event_str = publish_convert_up_str(order)
    else:
        event_str = f"🖋️🚜 Published {_order_label(order)} {shorten_hash(order['blueprintHash'])}"
    event_str += links_footer(event_log.receipt, farmer=order['publisher'])
    return event_str

def cancel_blueprint_str(event_log):
    blueprint_hash = f"0x{event_log.args.blueprintHash.hex()}"
    order = find_tractor_order(blueprint_hash, event_log.blockNumber)
    if order['orderType'] == "SOW":
        event_str = cancel_sow_str(order)
    elif order['orderType'] == "CONVERT_UP":
        event_str = cancel_convert_up_str(order)
    else:
        event_str = f"❌🚜 Cancelled {_order_label(order)} {shorten_hash(order['blueprintHash'])}"
    event_str += links_footer(event_log.receipt, farmer=order['publisher'])
    return event_str

def tractor_str(event_log):
    blueprint_hash = f"0x{event_log.args.blueprintHash.hex()}"
    execution = find_tractor_execution(blueprint_hash, event_log.args.nonce, event_log.blockNumber)
    order = find_tractor_order(blueprint_hash, event_log.blockNumber)
    if order['orderType'] == "SOW":
        event_str = execute_sow_str(execution, order)
    elif order['orderType'] == "CONVERT_UP":
        event_str = execute_convert_up_str(execution, order)
    else:
        event_str = f"💥🚜 Executed {_order_label(order, execution)} {shorten_hash(order['blueprintHash'])}"
    event_str += links_footer(event_log.receipt, farmer=order['publisher'])
    return event_str

@retryable(max_retries=12, retry_delay=10, show_retry_error=False)
def find_tractor_order(blueprint_hash: str, min_block: int) -> dict:
    url = f"{API_ENDPOINT}/tractor/orders"
    payload = {
        "blueprintHash": blueprint_hash
    }
    
    response = requests.post(url, json=payload)
    response.raise_for_status()

    body = response.json()
    if body['lastUpdated'] < min_block:
        raise Exception(f"API is not up to date yet, might retry...")
    
    # Only one order can exist for a blueprint hash
    return body['orders'][0]

@retryable(max_retries=12, retry_delay=10, show_retry_error=False)
def find_tractor_execution(blueprint_hash: str, nonce: int, min_block: int) -> dict:
    url = f"{API_ENDPOINT}/tractor/executions"
    payload = {
        "blueprintHash": blueprint_hash,
        "limit": 10000
    }
    
    response = requests.post(url, json=payload)
    response.raise_for_status()

    body = response.json()
    if body['lastUpdated'] < min_block:
        raise Exception(f"API is not up to date yet, might retry...")
    
    # Find the execution with matching nonce
    return [execution for execution in body['executions'] if int(execution['nonce']) == nonce][0]
