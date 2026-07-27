"""GATT registry and wire-format codecs for the OptoGrid device.

`CHARACTERISTICS` is the single source of truth for every GATT attribute
(name, wire type, display unit, full-read grouping); `UUID_NAME_MAP` and
`uuid_to_type` are derived from it. `encode_value`/`decode_value` translate
between raw BLE bytes and the string values used on the command channel.

Pure and stateless — safe to unit-test without a Bluetooth stack.
"""
import struct
from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class Characteristic:
    """Metadata for one GATT attribute (service or characteristic)."""
    name: str
    ctype: Optional[str] = None       # wire type; None for services (no readable value)
    unit: str = ""                    # display unit for the full GATT read
    array_capable: bool = False       # may hold a per-step array when sequence_length > 1
    read_group: Optional[str] = None  # "opto_control" | "state" | None (full-read grouping)


CHARACTERISTICS: dict[str, Characteristic] = {
    # Services (name only; no readable wire value)
    "56781400-5678-1234-1234-5678abcdeff0": Characteristic("Device Info"),
    "56781401-5678-1234-1234-5678abcdeff0": Characteristic("Opto Control"),
    "56781402-5678-1234-1234-5678abcdeff0": Characteristic("Data Streaming"),
    "0000fe59-0000-1000-8000-00805f9b34fb": Characteristic("Secure DFU"),

    # Device Info characteristics
    "56781500-5678-1234-1234-5678abcdeff0": Characteristic("Device ID", "string"),
    "56781501-5678-1234-1234-5678abcdeff0": Characteristic("Firmware Version", "string"),
    "56781503-5678-1234-1234-5678abcdeff0": Characteristic("uLED Color", "string"),
    "56781504-5678-1234-1234-5678abcdeff0": Characteristic("uLED Check", "uint64"),
    "56781506-5678-1234-1234-5678abcdeff0": Characteristic("Battery Voltage", "uint16"),
    "56781507-5678-1234-1234-5678abcdeff0": Characteristic("Status LED state", "bool", "bool", read_group="state"),
    "56781508-5678-1234-1234-5678abcdeff0": Characteristic("Sham LED state", "bool", "bool", read_group="state"),
    "56781509-5678-1234-1234-5678abcdeff0": Characteristic("Device Log", "string"),
    "5678150a-5678-1234-1234-5678abcdeff0": Characteristic("Last Stim Time", "uint32"),

    # Opto Control characteristics
    "56781600-5678-1234-1234-5678abcdeff0": Characteristic("Sequence Length", "uint8", "count", read_group="opto_control"),
    "56781601-5678-1234-1234-5678abcdeff0": Characteristic("LED Selection", "uint64", "bitmap", array_capable=True, read_group="opto_control"),
    "56781602-5678-1234-1234-5678abcdeff0": Characteristic("Duration", "uint16", "ms", array_capable=True, read_group="opto_control"),
    "56781603-5678-1234-1234-5678abcdeff0": Characteristic("Period", "uint16", "ms", array_capable=True, read_group="opto_control"),
    "56781604-5678-1234-1234-5678abcdeff0": Characteristic("Pulse Width", "uint16", "ms", array_capable=True, read_group="opto_control"),
    "56781605-5678-1234-1234-5678abcdeff0": Characteristic("Amplitude", "uint8", "%", array_capable=True, read_group="opto_control"),
    "56781606-5678-1234-1234-5678abcdeff0": Characteristic("PWM Frequency", "uint32", "Hz", array_capable=True, read_group="opto_control"),
    "56781607-5678-1234-1234-5678abcdeff0": Characteristic("Ramp Up Time", "uint16", "ms", array_capable=True, read_group="opto_control"),
    "56781608-5678-1234-1234-5678abcdeff0": Characteristic("Ramp Down Time", "uint16", "ms", array_capable=True, read_group="opto_control"),
    "56781609-5678-1234-1234-5678abcdeff0": Characteristic("Trigger", "bool"),

    # IMU characteristics
    "56781700-5678-1234-1234-5678abcdeff0": Characteristic("IMU Enable", "bool", "bool", read_group="state"),
    "56781701-5678-1234-1234-5678abcdeff0": Characteristic("IMU Sample Rate", "uint8"),
    "56781702-5678-1234-1234-5678abcdeff0": Characteristic("IMU Resolution", "uint8"),
    "56781703-5678-1234-1234-5678abcdeff0": Characteristic("IMU Data", "uint32+int16[9]"),

    # Secure DFU characteristic
    "8ec90003-f315-4f60-9fb8-838830daea50": Characteristic("Buttonless DFU Without Bonds", "bool"),
}

# Derived lookups — kept so existing call sites (UUID_NAME_MAP.get / uuid_to_type.get)
# work unchanged. Services have no wire type and are excluded from uuid_to_type.
UUID_NAME_MAP = {uuid: c.name for uuid, c in CHARACTERISTICS.items()}
uuid_to_type = {uuid: c.ctype for uuid, c in CHARACTERISTICS.items() if c.ctype is not None}


@dataclass(frozen=True)
class Codec:
    """Encode/decode pair for one wire type."""
    decode: Callable[[bytes], str]
    encode: Callable[[str], bytes]


def _decode_imu(data: bytes) -> str:
    """Decode the IMU packet: uint32 sample count followed by 9 int16 sensor values."""
    sample_count = int.from_bytes(data[:4], byteorder='little')
    imu_values = [struct.unpack('<h', data[4 + i:4 + i + 2])[0] for i in range(0, 18, 2)]
    return f"{sample_count}, " + ", ".join(str(val) for val in imu_values)


def _uint(nbytes: int, fmt: str) -> Codec:
    """Little-endian unsigned integer codec of the given byte width."""
    return Codec(
        decode=lambda d: str(int.from_bytes(d[:nbytes], byteorder='little')),
        encode=lambda v: struct.pack(fmt, int(v)),
    )


def _decode_only(type_name: str) -> Callable[[str], bytes]:
    """Encoder for read-only wire types; raises if anything tries to write one."""
    def _raise(_value: str) -> bytes:
        raise ValueError(f"{type_name} is decode-only")
    return _raise


# Fallback for unknown / "hex" types: raw hex in both directions.
_HEX_CODEC = Codec(
    decode=lambda data: data.hex(),
    encode=lambda value: bytes.fromhex(value.replace(' ', '')),
)

# Wire type -> Codec. Any type not listed here falls back to _HEX_CODEC (the "hex"
# default). "uint32+int16[9]" (the IMU packet) is decode-only: it is read via notify
# and never written, so encoding one is a programming error.
CODECS: dict[str, Codec] = {
    "string": Codec(lambda d: d.decode("utf-8").rstrip("\x00"),
                    lambda v: v.encode("utf-8")),
    "uint8": Codec(lambda d: str(d[0]),
                   lambda v: struct.pack('<B', int(v))),
    "uint16": _uint(2, '<H'),
    "uint32": _uint(4, '<I'),
    "uint64": _uint(8, '<Q'),
    "float": Codec(lambda d: str(struct.unpack('<f', d[:4])[0]),
                   lambda v: struct.pack('<f', float(v))),
    "bool": Codec(lambda d: "True" if d[0] == 1 else "False",
                  lambda v: struct.pack('<B', 1 if v.lower() in ['true', '1', 'yes'] else 0)),
    "uint32+int16[9]": Codec(_decode_imu, _decode_only("uint32+int16[9]")),
}


def decode_value(uuid: str, data: bytes) -> str:
    """Decode byte data based on the characteristic's wire type."""
    codec = CODECS.get(uuid_to_type.get(uuid, "hex"), _HEX_CODEC)
    try:
        return codec.decode(data)
    except Exception:
        return "<decode error>"


def encode_value(uuid: str, value_str: str) -> bytes:
    """Convert string input to bytes for writing to a BLE characteristic."""
    type_str = uuid_to_type.get(uuid, "hex")
    codec = CODECS.get(type_str, _HEX_CODEC)
    try:
        return codec.encode(value_str)
    except Exception as e:
        raise ValueError(f"Failed to encode value '{value_str}' as {type_str}: {e}")
