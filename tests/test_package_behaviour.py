"""Behaviour of the installed packages that the alerts depend on."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("RPC_URL", "localhost:8545")
os.environ.setdefault("ENS_RPC_URL", "http://localhost:8545")

from ens.utils import address_to_reverse_domain, raw_name_to_hash
from eth_abi import encode
from web3 import Web3
from web3.datastructures import AttributeDict

from data_access.contracts.util import get_beanstalk_contract
from monitors.messages import tractor


class PackageBehaviourTest(unittest.TestCase):
    def test_order_hash_is_read_from_a_decoded_publish_event(self):
        digest = bytes.fromhex("12" * 32)
        blueprint = "(address,bytes,bytes32[],uint256,uint256,uint256)"
        data = encode([f"({blueprint},bytes32,bytes)"], [(("0x" + "11" * 20, b"", [], 1, 2, 3), digest, b"")])
        log = {
            "address": "0x" + "22" * 20, "data": data, "logIndex": 0, "transactionIndex": 0, "blockNumber": 1,
            "topics": [Web3.keccak(text=f"PublishRequisition(({blueprint},bytes32,bytes))")],
            "transactionHash": bytes(32), "blockHash": bytes(32),
        }
        event = get_beanstalk_contract().events.PublishRequisition().process_log(AttributeDict(log))
        event = AttributeDict({**event, "receipt": None})
        order = {"orderType": None, "publisher": None, "blueprintHash": "0x" + digest.hex()}
        with patch.object(tractor, "find_tractor_order", return_value=order) as find, \
                patch.object(tractor, "links_footer", return_value=""):
            tractor.publish_requisition_str(event)
        find.assert_called_once_with("0x" + digest.hex(), 1)

    def test_reverse_names_can_be_hashed(self):
        node = raw_name_to_hash(address_to_reverse_domain("0xcBC94F1C3578C61137cAD3dd7C49fd56FE0720A2"))
        self.assertEqual("485d00d67a851d351ad88d9b26550adef21ad93405b9d55e52a08ee9521fcee1", node.hex())


if __name__ == "__main__":
    unittest.main()
