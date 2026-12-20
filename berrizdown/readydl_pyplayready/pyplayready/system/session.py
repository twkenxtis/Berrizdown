import time
from typing import Optional

from Crypto.Random import get_random_bytes

from berrizdown.readydl_pyplayready.pyplayready.license.key import Key
from berrizdown.readydl_pyplayready.pyplayready.crypto.ecc_key import ECCKey
from berrizdown.readydl_pyplayready.pyplayready.license.xml_key import XmlKey


class Session:
    def __init__(self, number: int):
        self.number = number
        self.id = get_random_bytes(16)
        self.xml_key = XmlKey()
        self.signing_key: Optional[ECCKey] = None
        self.encryption_key: Optional[ECCKey] = None
        self.keys: list[Key] = []
        self.opened_at: float = time.time()
