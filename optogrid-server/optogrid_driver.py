import logging
from typing import Optional

from bleak import BleakScanner, BleakClient, BLEDevice

from gatt_codec import CHARACTERISTICS, UUID_NAME_MAP, decode_value, encode_value


class OptoGridDriver:
    """BLE transport and device commands for the OptoGrid.

    Owns the BleakClient and all GATT access. Emits raw IMU packets to the
    `on_imu` callback; knows nothing about ZMQ, fusion, or recording.
    """

    def __init__(self, on_imu=None, logger=None):
        self.logger = logger or logging.getLogger(__name__)
        self.on_imu = on_imu
        self.client: Optional[BleakClient] = None
        self.selected_device: Optional[BLEDevice] = None
        self.led_selection_value = 0
        self.imu_counter = 0
        self.trigger_uuid = "56781609-5678-1234-1234-5678abcdeff0"
        self.encoded_trigger_value = encode_value(self.trigger_uuid, "True")

    @property
    def is_connected(self) -> bool:
        return bool(self.client and self.client.is_connected)

    async def scan_devices(self) -> str:
        """Scan for available BLE devices"""
        try:
            self.logger.info("Scanning for BLE devices...")
            devices = await BleakScanner.discover(timeout=4)
            # Filter devices that contain 'O' in their name (capital O only)
            device_list = [f"{d.name} ({d.address})" for d in devices if d.name and 'O' in d.name]
            if device_list:
                self.logger.info(f"Found devices: {device_list}")
                return "\n".join(device_list)
            else:
                self.logger.info("No BLE devices containing 'O' found")
                return "No BLE devices found"
        except Exception as e:
            self.logger.error(f"Scan error: {e}")
            return f"Scan failed: {str(e)}"

    async def get_status(self) -> str:
        """Get current connection status"""
        try:
            if self.client and self.client.is_connected:
                if self.selected_device:
                    device_name = getattr(self.selected_device, 'name', 'Unknown Device')
                    device_address = getattr(self.selected_device, 'address', 'Unknown Address')
                    return f"Connected to {device_name} ({device_address})"
                else:
                    return "Connected to Unknown Device"
            else:
                return "Disconnected"
        except Exception as e:
            self.logger.error(f"Status check error: {e}")
            return "Disconnected"

    async def connect_device(self, device_identifier: str) -> str:
        """Connect to specified BLE device by UUID/address or name"""
        try:
            # Disconnect existing connection
            if self.client and self.client.is_connected:
                await self.client.disconnect()
                self.client = None
            
            # Check if device_identifier looks like a UUID/MAC address
            # UUID format: XXXXXXXX-XXXX-XXXX-XXXX-XXXXXXXXXXXX
            # MAC format: XX:XX:XX:XX:XX:XX or similar
            is_uuid_or_address = (
                len(device_identifier) == 36 and device_identifier.count('-') == 4 or  # UUID format
                len(device_identifier) == 17 and ':' in device_identifier or  # MAC address format
                len(device_identifier) > 10 and all(c in '0123456789ABCDEFabcdef:-' for c in device_identifier)  # General address format
            )
            
            if is_uuid_or_address:
                # Connect directly using UUID/address without scanning
                self.logger.info(f"Connecting directly to device address: {device_identifier}")
                self.client = BleakClient(
                    device_identifier,
                    disconnected_callback=self.on_disconnect_callback
                )
                await self.client.connect()
                
                # Setup notifications
                await self.setup_notifications()
                
                # For direct connection, we don't have device name initially
                # Try to read device name from GATT characteristic
                device_name = device_identifier
                try:
                    device_name = await self.read_characteristic("56781500-5678-1234-1234-5678abcdeff0")  # Device ID
                except:
                    device_name = f"OptoGrid-{device_identifier[-4:]}"  # Fallback name
                
                # Create a mock device object for compatibility
                self.selected_device = type('Device', (), {
                    'name': device_name,
                    'address': device_identifier
                })()
                
                self.logger.info(f"Connected to {device_name} at {device_identifier}")
                return f"{device_name} Connected"
                
            else:
                # Original scanning method for device names
                self.logger.info(f"Scanning for device: {device_identifier}")
                devices = await BleakScanner.discover(timeout=4)
                matching_device = next((d for d in devices if d.name and device_identifier in d.name), None)
                
                if not matching_device:
                    return f"Device {device_identifier} not found"
                
                self.logger.info(f"Connecting to {matching_device.name}...")
                self.client = BleakClient(
                    matching_device.address,
                    disconnected_callback=self.on_disconnect_callback
                )
                await self.client.connect()
                
                # Setup notifications
                await self.setup_notifications()
                
                self.selected_device = matching_device
                self.logger.info(f"Connected to {matching_device.name}")
                return f"{matching_device.name} Connected"
            
        except Exception as e:
            self.logger.error(f"Connection error: {e}")
            return f"Connection failed: {str(e)}"

    async def gatt_read(self, uuid: str = None) -> str:
        """Read GATT characteristic(s) - single UUID or all characteristics"""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"
            
        try:
            if uuid:
                # Read single characteristic
                value = await self.read_characteristic(uuid)
                char_name = UUID_NAME_MAP.get(uuid, "Unknown Characteristic")
                return f"{char_name}: {value}"
            else:
                
                 # First, read sequence_length to determine if values are arrays
                sequence_length = 1
                try:
                    seq_len_str = await self.read_characteristic("56781600-5678-1234-1234-5678abcdeff0")
                    sequence_length = int(seq_len_str)
                    self.logger.info(f"Sequence length: {sequence_length}")
                except Exception as e:
                    self.logger.warning(f"Could not read sequence_length, defaulting to 1: {e}")
                    sequence_length = 1
                
                # Read all GATT characteristics - only Opto Control Service plus LED/IMU states
                gatt_table = []
                gatt_table.append("Service,Characteristic,UUID,Value,Unit")
                
                # Opto Control Service characteristics (name/unit/order from the registry)
                opto_control_chars = [
                    (uuid, c.name, c.unit)
                    for uuid, c in CHARACTERISTICS.items()
                    if c.read_group == "opto_control"
                ]

                # Array-capable characteristics (all except Sequence Length)
                array_capable_uuids = {
                    uuid for uuid, c in CHARACTERISTICS.items() if c.array_capable
                }
                
                for char_uuid, char_name, unit in opto_control_chars:
                    try:
                        # For array-capable characteristics with sequence_length > 1, decode as array
                        if char_uuid in array_capable_uuids and sequence_length > 1:
                            value = await self.read_characteristic_array(char_uuid, sequence_length)
                        else:
                            value = await self.read_characteristic(char_uuid)
                        
                        service_name = "Opto Control" if char_uuid == opto_control_chars[0][0] else ""
                        gatt_table.append(f"{service_name},{char_name},{char_uuid},{value},{unit}")
                    except Exception as e:
                        gatt_table.append(f",{char_name},{char_uuid},ERROR: {str(e)},{unit}")
                
                # Device state characteristics for GUI updates (from the registry)
                state_chars = [
                    (uuid, c.name, c.unit)
                    for uuid, c in CHARACTERISTICS.items()
                    if c.read_group == "state"
                ]
                
                for char_uuid, char_name, unit in state_chars:
                    try:
                        value = await self.read_characteristic(char_uuid)
                        service_name = "Device State" if char_uuid == state_chars[0][0] else ""
                        gatt_table.append(f"{service_name},{char_name},{char_uuid},{value},{unit}")
                    except Exception as e:
                        gatt_table.append(f",{char_name},{char_uuid},ERROR: {str(e)},{unit}")
                
                return "\n".join(gatt_table)
                
        except Exception as e:
            self.logger.error(f"GATT read error: {e}")
            return f"GATT read failed: {str(e)}"

    async def read_characteristic_array(self, uuid: str, array_length: int) -> str:
        """Read an array characteristic - decode each element separately"""
        try:
            raw_bytes = await self.client.read_gatt_char(uuid)
            
            # Get the byte size for a single element by encoding a dummy value
            single_encoded = encode_value(uuid, "0")
            element_size = len(single_encoded)
            
            decoded_elements = []
            for i in range(array_length):
                start_idx = i * element_size
                end_idx = start_idx + element_size
                element_bytes = raw_bytes[start_idx:end_idx]
                decoded_element = decode_value(uuid, element_bytes)
                decoded_elements.append(decoded_element)
            
            # Return as comma-separated string
            return " ".join(decoded_elements)
            
        except Exception as e:
            self.logger.error(f"Error reading array characteristic {uuid}: {e}")
            raise

    async def setup_notifications(self):
        """Setup BLE notifications"""
        try:
            # Device log notifications
            device_log_uuid = "56781509-5678-1234-1234-5678abcdeff0"
            await self.client.start_notify(device_log_uuid, self.handle_device_log_notification)
            
            # IMU data notifications
            imu_data_uuid = "56781703-5678-1234-1234-5678abcdeff0"
            await self.client.start_notify(imu_data_uuid, self.handle_imu_data_notification)
            
            # LED check notifications
            # led_check_uuid = "56781504-5678-1234-1234-5678abcdeff0"
            # await self.client.start_notify(led_check_uuid, self.handle_led_check_notification)
            
            self.logger.info("BLE notifications enabled")
        except Exception as e:
            self.logger.error(f"Notification setup error: {e}")
            raise

    def on_disconnect_callback(self, client):
        """Handle unexpected disconnections"""
        self.logger.warning(f"BLE device disconnected unexpectedly at sample {self.imu_counter}")

    async def handle_device_log_notification(self, sender: int, data: bytearray):
        """Handle device log notifications"""
        try:
            null_index = data.find(0)
            if null_index != -1:
                message = data[:null_index].decode('utf-8', errors='replace')
            else:
                message = data.decode('utf-8', errors='replace')
            self.logger.info(f"ble_log: {message}")
        except Exception as e:
            self.logger.error(f"Error in device log handler: {str(e)}")

    async def handle_led_check_notification(self, sender: int, data: bytearray):
        """Handle LED check notifications"""
        try:
            led_check_val = int.from_bytes(data[:8], byteorder='little')
            self.logger.info(f"LED check updated: {led_check_val:064b}")
        except Exception as e:
            self.logger.error(f"Error in LED check handler: {str(e)}")

    async def read_characteristic(self, uuid: str) -> str:
        """Read a characteristic value and decode it"""
        val = await self.client.read_gatt_char(uuid)
        return decode_value(uuid, val)

    async def read_battery(self) -> str:
        """Read battery voltage"""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"
            
        try:
            device_name = await self.read_characteristic("56781500-5678-1234-1234-5678abcdeff0")
            voltage_str = await self.read_characteristic("56781506-5678-1234-1234-5678abcdeff0")
            voltage = int(voltage_str)
            
            return f"{device_name} Battery Voltage = {voltage} mV"
        except Exception as e:
            return f"Battery read failed: {str(e)}"

    async def read_uled_check(self) -> str:
        """Read uLED Check value"""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"
        
        try:
            # UUID for uLED Check characteristic
            uled_check_uuid = "56781504-5678-1234-1234-5678abcdeff0"
            
            # Read the characteristic value
            uled_check_value = await self.read_characteristic(uled_check_uuid)
            
            # Log and return the value
            self.logger.info(f"uLED Check: {uled_check_value}")
            return f"uLED Check = {uled_check_value}"
        except Exception as e:
            self.logger.error(f"Failed to read uLED Check: {e}")
            return f"uLED Check read failed: {str(e)}"

    async def read_last_stim_time(self) -> str:
        """Read the last stimulation time"""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"
        
        try:
            # UUID for Last Stim Time characteristic
            last_stim_uuid = "5678150a-5678-1234-1234-5678abcdeff0"
            
            # Read the characteristic value
            last_stim_value = await self.read_characteristic(last_stim_uuid)
            
            # Log and return the value
            self.logger.info(f"Last Stim Time: {last_stim_value} ms")
            return f"Last Stim Time = {last_stim_value} ms"
        except Exception as e:
            self.logger.error(f"Failed to read Last Stim Time: {e}")
            return f"Last Stim Time read failed: {str(e)}"

    async def program_device(self, program_data: dict) -> str:
        """Program device parameters"""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"
            
        try:
            opto_char_map = {
                "sequence_length": "56781600-5678-1234-1234-5678abcdeff0",
                "led_selection": "56781601-5678-1234-1234-5678abcdeff0",
                "duration": "56781602-5678-1234-1234-5678abcdeff0",
                "period": "56781603-5678-1234-1234-5678abcdeff0",
                "pulse_width": "56781604-5678-1234-1234-5678abcdeff0",
                "amplitude": "56781605-5678-1234-1234-5678abcdeff0",
                "pwm_frequency": "56781606-5678-1234-1234-5678abcdeff0",
                "ramp_up": "56781607-5678-1234-1234-5678abcdeff0",
                "ramp_down": "56781608-5678-1234-1234-5678abcdeff0"
            }
            
            # Write sequence_length first to establish array size
            if "sequence_length" in program_data and "sequence_length" in opto_char_map:
                uuid = opto_char_map["sequence_length"]
                value = program_data["sequence_length"]
                encoded_value = encode_value(uuid, str(value))
                await self.client.write_gatt_char(uuid, encoded_value)
                self.logger.info(f"Written sequence_length: {value}")
            
            # Write remaining characteristics
            for setting_name, value in program_data.items():
                if setting_name == "sequence_length":
                    continue  # Already written
                    
                if setting_name in opto_char_map:
                    uuid = opto_char_map[setting_name]
                    
                    # Handle both single values and arrays
                    if isinstance(value, (list, tuple)):
                        # Encode array: encode each element separately and concatenate
                        encoded_value = bytearray()
                        for v in value:
                            element_encoded = encode_value(uuid, str(v))
                            encoded_value.extend(element_encoded)
                        self.logger.info(f"Written {setting_name}: {value} (array of {len(value)} elements)")
                    else:
                        # Single value
                        encoded_value = encode_value(uuid, str(value))
                        self.logger.info(f"Written {setting_name}: {value}")
                    
                    await self.client.write_gatt_char(uuid, bytes(encoded_value))
                    
            
            return "Opto Programmed"
        except Exception as e:
            return f"Programming failed: {str(e)}"

    # Publishing a gui status message

    async def toggle_status_led(self, value: int) -> str:
        """Toggle Status LED on the device (0=off, 1=on)"""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"
        try:
            uuid = "56781507-5678-1234-1234-5678abcdeff0"  # Status LED state
            encoded_value = encode_value(uuid, str(value))
            await self.client.write_gatt_char(uuid, encoded_value)
            state = "on" if value else "off"
            self.logger.info(f"Status LED turned {state}")
            return f"Status LED turned {state}"
        except Exception as e:
            self.logger.error(f"Failed to toggle Status LED: {e}")
            return f"Failed to toggle Status LED: {str(e)}"

    async def toggle_sham_led(self, value: int) -> str:
        """Toggle Sham LED on the device (0=off, 1=on)"""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"
        try:
            uuid = "56781508-5678-1234-1234-5678abcdeff0"  # Sham LED state
            encoded_value = encode_value(uuid, str(value))
            await self.client.write_gatt_char(uuid, encoded_value)
            state = "on" if value else "off"
            self.logger.info(f"Sham LED turned {state}")
            return f"Sham LED turned {state}"
        except Exception as e:
            self.logger.error(f"Failed to toggle Sham LED: {e}")
            return f"Failed to toggle Sham LED: {str(e)}"

    async def enable_imu(self) -> str:
        """Enable IMU on the device so it starts acquiring and streaming."""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"

        try:
            imu_enable_uuid = "56781700-5678-1234-1234-5678abcdeff0"
            current_state = await self.read_characteristic(imu_enable_uuid)

            if current_state.lower() == "true":
                self.logger.info("IMU is already enabled")
            else:
                encoded_value = encode_value(imu_enable_uuid, "True")
                await self.client.write_gatt_char(imu_enable_uuid, encoded_value)
                self.logger.info("IMU enabled")

            return "IMU streaming started"
        except Exception as e:
            return f"IMU enable failed: {str(e)}"

    async def disable_imu(self) -> str:
        """Disable IMU on the device and stop streaming."""
        if not self.client or not self.client.is_connected:
            return "Not connected to device"

        try:
            imu_enable_uuid = "56781700-5678-1234-1234-5678abcdeff0"
            encoded_value = encode_value(imu_enable_uuid, "False")
            await self.client.write_gatt_char(imu_enable_uuid, encoded_value)
            return "IMU streaming stopped"
        except Exception as e:
            return f"IMU disable failed: {str(e)}"

    async def handle_imu_data_notification(self, sender: int, data: bytearray):
        """Forward the raw IMU packet to the on_imu callback."""
        try:
            self.imu_counter += 1
            if self.on_imu:
                self.on_imu(bytes(data))
        except Exception as e:
            self.logger.error(f"Error in IMU data handler: {str(e)}")

    async def trigger(self):
        """Write the trigger characteristic (BLE half of a stim trigger)."""
        await self.client.write_gatt_char(self.trigger_uuid, self.encoded_trigger_value)

    async def disconnect(self):
        """Disconnect the BLE client if connected."""
        if self.client and self.client.is_connected:
            try:
                await self.client.disconnect()
                self.logger.info("BLE disconnected")
            except Exception as e:
                self.logger.error(f"Error disconnecting BLE: {e}")
