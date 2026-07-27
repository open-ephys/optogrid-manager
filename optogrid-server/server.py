import asyncio
import struct
import threading
import logging
import signal
import time

from optogrid_driver import OptoGridDriver
from gpio_controller import GpioController
from client_transport import ClientTransport


class Server:
    """Coordinates ZMQ command/stream I/O with the OptoGrid BLE driver."""

    def __init__(self):
        self.setup_logging()

        # BLE driver — emits raw IMU packets to _publish_imu
        self.driver = OptoGridDriver(on_imu=self._publish_imu, logger=self.logger)

        # ZMQ transport: REP command channel + PUB raw-IMU stream
        self.transport = ClientTransport(logger=self.logger)

        # Store the main event loop
        self.loop = asyncio.get_event_loop()

        # Host-side hardware (TTL) trigger I/O over GPIO
        self.trigger_controller = GpioController(
            on_trigger=self.do_send_trigger,
            should_trigger=lambda: self.driver.is_connected,
            loop=self.loop,
            logger=self.logger,
        )

        # Start a new loop just for BLE operations
        self.ble_loop = asyncio.new_event_loop()
        threading.Thread(target=self.start_ble_loop, daemon=True).start()

        # Signal handlers for graceful shutdown
        signal.signal(signal.SIGINT, self.signal_handler)
        signal.signal(signal.SIGTERM, self.signal_handler)

    def start_ble_loop(self):
        asyncio.set_event_loop(self.ble_loop)
        self.ble_loop.run_forever()

    def setup_logging(self):
        logging.basicConfig(
            level=logging.INFO,
            format='%(asctime)s - %(levelname)s - %(message)s',
            handlers=[
                logging.StreamHandler(),
                logging.FileHandler('optogrid_headless.log')
            ]
        )
        self.logger = logging.getLogger(__name__)

    def signal_handler(self, signum, frame):
        self.logger.info(f"Received signal {signum}, shutting down...")
        self.transport.stop()

    async def run(self):
        self.logger.info("OptoGrid server started")
        await self.transport.serve(self.handle_command)
        await self.cleanup()

    async def handle_command(self, message: str) -> str:
        """Dispatch an incoming ZMQ command to the BLE driver."""
        try:
            if "optogrid.trigger" in message:
                return await self.send_trigger()

            elif "optogrid.scan" in message:
                return await self.driver.scan_devices()

            elif "optogrid.status" in message:
                return await self.driver.get_status()

            elif "optogrid.connect" in message:
                device_name = message.split('=')[1].strip()
                return await self.driver.connect_device(device_name)

            elif "optogrid.gattread" in message:
                if '=' in message:
                    uuid = message.split('=')[1].strip()
                    return await self.driver.gatt_read(uuid)
                else:
                    return await self.driver.gatt_read()

            elif "optogrid.enableIMU" in message:
                return await self.driver.enable_imu()

            elif "optogrid.disableIMU" in message:
                return await self.driver.disable_imu()

            elif "optogrid.readbattery" in message:
                return await self.driver.read_battery()

            elif "optogrid.readuLEDCheck" in message:
                return await self.driver.read_uled_check()

            elif "optogrid.readlastStim" in message:
                return await self.driver.read_last_stim_time()

            elif "optogrid.toggleStatusLED" in message:
                try:
                    led_value = int(message.split('=')[1].strip())
                    return await self.driver.toggle_status_led(led_value)
                except Exception as e:
                    return f"ERROR: Invalid value for toggleStatusLED: {e}"

            elif "optogrid.toggleShamLED" in message:
                try:
                    led_value = int(message.split('=')[1].strip())
                    return await self.driver.toggle_sham_led(led_value)
                except Exception as e:
                    return f"ERROR: Invalid value for toggleShamLED: {e}"

            elif "optogrid.program" in message:
                self.transport.send_string("Ready for program data")
                program_data = self.transport.recv_string()
                return await self.driver.program_device(eval(program_data))

            return f"Unknown command: {message}"

        except Exception as e:
            self.logger.error(f"Command error: {e}")
            return f"ERROR: {str(e)}"

    async def send_trigger(self) -> str:
        if not self.driver.is_connected:
            return "Not connected to device"
        try:
            await self.do_send_trigger()
            return "Opto Triggered"
        except Exception as e:
            return f"Trigger failed: {str(e)}"

    async def do_send_trigger(self):
        """BLE write + GPIO feedback pulse."""
        await self.driver.trigger()
        self.trigger_controller.feedback_pulse_on()
        self.logger.info("Sent opto trigger")
        self.trigger_controller.feedback_pulse_off()

    def _publish_imu(self, data: bytes):
        """Publish a raw IMU packet as [topic, payload] on the PUB socket.

        Payload: <22-byte device packet: uint32 sample + 9x int16><float64 host timestamp>.
        """
        payload = bytes(data) + struct.pack('<d', time.time())
        self.transport.publish(b"IMU", payload)

    async def cleanup(self):
        self.logger.info("Cleaning up resources...")
        await self.driver.disconnect()
        self.transport.close()
