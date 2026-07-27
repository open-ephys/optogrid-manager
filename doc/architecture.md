# Architecture

## Modules

| File | Class | Concern |
|---|---|---|
| `gatt_codec.py` | *(functions + tables)* | translate bytes <-> typed values |
| `optogrid_driver.py` | `OptoGridDriver` | communicate over BLE |
| `gpio_controller.py` | `GpioController` | control trigger and sync IO |
| `client_transport.py` | `ClientTransport` | transmit/receive bytes on network |
| `server.py` | `Server` | coordinate the above interfaces with external devices |

## Data flow

```mermaid
flowchart TD
    OG["OptoGrid BLE device"]

    subgraph PI["Server device"]
        HT["gpio_controller"]
        COORD["server"]
        TRANS["client_transport"]
        DD["optogrid_driver w/ gatt_codec"]
    end

    CLIENT["Client device"]

    EXT["External device"]

    OG -->|"GATT notifications<br/>(IMU, battery)"| DD
    OG -->|"GATT indication<br/>(sync)"| DD
    DD -->|"GATT writes<br/>(config, trigger)"| OG
    DD -->|"imu, battery, sync, port status"| COORD
    COORD -->|"trigger, config"| DD
    EXT -->|"rising edge trigger"| HT
    HT -->|"trigger request"| COORD
    COORD -->|"emit sync pulse"| HT
    HT -->|"sync pulse"| EXT
    COORD -->|"imu, battery, sync, port status"| TRANS
    TRANS -->|"config, trigger request"| COORD
    TRANS -->|"PUB/SUB: IMU, battery, sync, port status"| CLIENT
    CLIENT -->|"REQ/REP: config, trigger request"| TRANS

```

`server.py` instantiates and wires together all other modules. `main.py` launches `server.py`.

## ZMQ patterns

**REQ/REP** - client sends a request, server sends exactly one reply before either can proceed. Used for commands (config, trigger) where the client needs confirmation the command landed.

**PUB/SUB** - server publishes messages to all subscribers with no reply. Used for the IMU data stream (~100 Hz): one-way, fire-and-forget, and any number of clients can subscribe simultaneously. A REP socket cannot carry an unsolicited stream, so commands and stream are kept on separate sockets to prevent head-of-line blocking.

> [!NOTE]
> Consider switching the data stream to **PUSH/PULL**? PUSH/PULL applies backpressure when the client is slow, preventing dropped samples at the cost of limiting the stream to one connected client at a time.

## BLE GATT

**Notifications** - peripheral pushes a characteristic value to the central with no acknowledgment. Used for continuous IMU and battery data.

**Indications** - same as notifications but the central must send an ATT-layer ACK before the peripheral will send the next one. Used for sync data.

**Writes with response** - central writes a value to a peripheral characteristic; peripheral sends an ATT ACK confirming receipt. Used when confirmation that a command landed is required.

**Writes without response** - central writes to a peripheral characteristic with no acknowledgment. Fire and forget.
