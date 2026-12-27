import re
from constants.config import ENS_RPC_URL
from tools.util import retryable
from ens.utils import address_to_reverse_domain, is_none_or_zero_address, raw_name_to_hash
from web3 import Web3

# ENS is always eth mainnet, needs separate Web3 instance
w3 = Web3(Web3.HTTPProvider(ENS_RPC_URL))

RESOLVER_NAME_ABI = [
    {
        "type": "function",
        "name": "name",
        "stateMutability": "view",
        "inputs": [{"name": "node", "type": "bytes32"}],
        "outputs": [{"name": "", "type": "string"}],
    }
]

def reverse_record(address):
    """Return the name in the ENS reverse record of an address, or None.

    w3.ens.name() is stricter: it returns no name if the name does not resolve back to the address.
    """
    node = raw_name_to_hash(address_to_reverse_domain(address))
    resolver = w3.ens.ens.functions.resolver(node).call()
    if is_none_or_zero_address(resolver):
        return None
    name = w3.eth.contract(address=resolver, abi=RESOLVER_NAME_ABI).functions.name(node).call()
    return None if is_none_or_zero_address(name) else name

@retryable()
def format_address_ens(address, sanitize=False):
    name = reverse_record(address)
    if name is None:
        return shorten_hash(address)

    if sanitize:
        return re.sub(r'[^a-zA-Z0-9._\- ]', '', name)
    return name

def shorten_hash(address: str) -> str:
    if len(address) > 10 and address.startswith("0x"):
        return f"{address[:6]}...{address[-4:]}"
    return address

if __name__ == '__main__':
    with_eth_ens = format_address_ens('0xd8dA6BF26964aF9D7eEd9e03E53415D37aA96045')
    with_base_ens = format_address_ens('0x9d32572997DA4948063E3Fc11c2552Eb82F7208E')
    with_emoji = format_address_ens('0x5F9D92f292CFEBa73E4333cF0014d84A7427048d')
    with_no_ens = format_address_ens('0x12121212312312312312312312312312321abcde')
    print(with_eth_ens)
    print(with_base_ens)
    print(with_emoji)
    print(with_no_ens)
