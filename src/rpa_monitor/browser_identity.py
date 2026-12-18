"""Pin the local read service to this Windows user's non-exportable CNG key."""

import base64
import ctypes as ct
import hashlib
from pathlib import Path


PUBLIC = Path(__file__).resolve().parents[2] / "browser/yingdao-plan-read/desktop.pub"
NAME = "RpaSentinel.PlanReader.v1"


class DesktopIdentity:
    def __init__(self, *, install=False):
        self.lib = ct.WinDLL("ncrypt")
        self.provider, self.key = ct.c_void_p(), ct.c_void_p()
        try:
            self.check(self.lib.NCryptOpenStorageProvider(ct.byref(self.provider),
                       "Microsoft Software Key Storage Provider", 0))
            status = self.lib.NCryptOpenKey(self.provider, ct.byref(self.key), NAME, 0, 0x40)
            if status & 0xffffffff == 0x80090016 and install:
                self.check(self.lib.NCryptCreatePersistedKey(self.provider, ct.byref(self.key),
                           "ECDSA_P256", NAME, 0, 0))
                self.check(self.lib.NCryptFinalizeKey(self.key, 0))
            else:
                self.check(status)
            blob, size = ct.create_string_buffer(72), ct.c_ulong()
            self.check(self.lib.NCryptExportKey(self.key, None, "ECCPUBLICBLOB", None,
                       blob, len(blob), ct.byref(size), 0))
            if size.value != 72 or blob.raw[:4] != b"ECS1":
                raise OSError("本机公钥格式不符")
            public = base64.b64encode(b"\x04" + blob.raw[8:])
            if install and not PUBLIC.exists():
                with PUBLIC.open("xb") as output:
                    output.write(public)
            if PUBLIC.read_bytes().strip() != public:
                raise OSError("已配对的哨兵公钥不符")
        except Exception:
            self.close()
            raise

    @staticmethod
    def check(status):
        if status:
            raise OSError("请在本机完成哨兵插件配对")

    def sign(self, message):
        value = hashlib.sha256(message.encode()).digest()
        signature, size = ct.create_string_buffer(64), ct.c_ulong()
        self.check(self.lib.NCryptSignHash(self.key, None, value, len(value),
                   signature, len(signature), ct.byref(size), 0x40))
        if size.value != 64:
            raise OSError("本机签名失败")
        return base64.b64encode(signature.raw).decode()

    def close(self):
        for handle in (self.key, self.provider):
            if handle.value:
                self.lib.NCryptFreeObject(handle)
                handle.value = None


if __name__ == "__main__":
    identity = DesktopIdentity(install=True)
    identity.close()
    print("已核对本机哨兵配对公钥。")
