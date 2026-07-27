"""Host-side hardware (TTL) trigger I/O over GPIO.

Wraps an input line (rising edge -> fire a trigger callback) and an output line
(feedback pulse). When gpiozero is unavailable (e.g. off a Raspberry Pi) this
degrades to no-ops so the rest of the backend runs unchanged.
"""
import asyncio
import logging

try:
    from gpiozero import Button, OutputDevice
    GPIO_AVAILABLE = True
except ImportError:
    GPIO_AVAILABLE = False

TRIGGER_GPIO_PIN = 21  # GPIO pin to monitor for trigger input
TRIGGER_FEEDBACK_PIN = 20  # GPIO pin to output trigger feedback pulse


class GpioController:
    """Owns the trigger input edge detector and the feedback pulse output."""

    def __init__(self, on_trigger, should_trigger, loop, logger=None,
                 trigger_pin=TRIGGER_GPIO_PIN, feedback_pin=TRIGGER_FEEDBACK_PIN):
        # on_trigger: coroutine function scheduled on the main loop on a rising edge
        # should_trigger: predicate gating whether an edge fires the trigger
        self.on_trigger = on_trigger
        self.should_trigger = should_trigger
        self.loop = loop
        self.logger = logger or logging.getLogger(__name__)
        self.available = GPIO_AVAILABLE
        self.gpio_pin = trigger_pin
        self.pulse_pin = feedback_pin
        self.button = None
        self.pulse_out = None

        # Setup GPIO with nuclear option
        if GPIO_AVAILABLE:
            try:
                self.setup_gpio_trigger(self.gpio_pin)
                self.pulse_out = OutputDevice(self.pulse_pin, initial_value=False)
            except Exception as e:
                self.logger.error(f"GPIO setup completely failed: {e}")
                # Don't exit, continue without GPIO

    def setup_gpio_trigger(self, pin):
        """Setup GPIO pin for rising edge detection using gpiozero"""
        try:
            self.logger.info(f"Setting up GPIO {pin} for rising edge detection...")

            # Create a Button object for the pin
            self.button = Button(pin, pull_up=False)

            # Attach the callback to the rising edge
            self.button.when_pressed = self.gpio_trigger_callback

            self.logger.info(f"GPIO {pin} successfully configured using gpiozero")
        except Exception as e:
            self.logger.error(f"Failed to setup GPIO {pin} using gpiozero: {e}")

    def gpio_trigger_callback(self):
        """Callback function for GPIO interrupt"""
        # Trigger device if ready
        if self.should_trigger():
            try:
                # Schedule trigger immediately (no latency)
                future = asyncio.run_coroutine_threadsafe(self.on_trigger(), self.loop)
                # Add non-blocking callback to check result
                future.add_done_callback(self._on_gpio_trigger_complete)
                self.logger.info("GPIO trigger scheduled")
            except Exception as e:
                self.logger.error(f"Failed to schedule trigger from GPIO: {e}")
        else:
            self.logger.warning("GPIO trigger ignored - device not connected")

        print(f"[GPIOZERO] Rising edge detected on GPIO {self.gpio_pin}")
        self.logger.info(f"Rising edge detected on GPIO {self.gpio_pin}")

    def _on_gpio_trigger_complete(self, future):
        """Handle GPIO trigger completion (success/failure)"""
        try:
            future.result()  # This will raise if there was an exception
            self.logger.info("GPIO trigger executed successfully")
        except Exception as e:
            self.logger.error(f"GPIO trigger failed: {e}")

    def feedback_pulse_on(self):
        """Raise the feedback pulse line (no-op when GPIO is unavailable)."""
        if self.available:
            self.pulse_out.on()

    def feedback_pulse_off(self):
        """Lower the feedback pulse line (no-op when GPIO is unavailable)."""
        if self.available:
            self.pulse_out.off()
