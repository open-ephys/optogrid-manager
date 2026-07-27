"""ZMQ transport for the OptoGrid backend.

Owns the command socket (REP :5555) and the raw-IMU stream socket (PUB :5556).
Knows nothing about OptoGrid semantics: it moves bytes and runs the request loop,
delegating each command to a handler supplied by the coordinator.
"""
import asyncio
import logging
import socket

import zmq


def get_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # doesn't have to be reachable
        s.connect(('10.255.255.255', 1))
        ip = s.getsockname()[0]
    except Exception:
        ip = '127.0.0.1'
    finally:
        s.close()
    return ip


class ClientTransport:
    """REP command channel + PUB stream channel over ZMQ."""

    def __init__(self, cmd_port: int = 5555, pub_port: int = 5556, logger=None):
        self.logger = logger or logging.getLogger(__name__)
        self.running = True

        ip = get_ip()
        self.context = zmq.Context()

        # REQ/REP socket for commands
        self.cmd_socket = self.context.socket(zmq.REP)
        self.cmd_socket.bind(f"tcp://0.0.0.0:{cmd_port}")
        self.logger.info(f"ZMQ REP server listening on tcp://{ip}:{cmd_port}...")

        # PUB socket streaming raw IMU packets to subscribers
        self.pub_socket = self.context.socket(zmq.PUB)
        self.pub_socket.bind(f"tcp://0.0.0.0:{pub_port}")
        self.logger.info(f"ZMQ PUB server streaming on tcp://{ip}:{pub_port}...")

    async def serve(self, handler):
        """Run the command loop, dispatching each message to `handler(msg) -> reply`."""
        while self.running:
            try:
                # Non-blocking receive with timeout
                try:
                    message = self.cmd_socket.recv_string(zmq.NOBLOCK)
                    self.logger.info(f"Received ZMQ command: {message}")
                    response = await handler(message)
                    self.cmd_socket.send_string(response)
                except zmq.Again:
                    # No message available, sleep briefly
                    await asyncio.sleep(0.01)
                    continue

            except Exception as e:
                self.logger.error(f"Error in main loop: {e}")
                try:
                    self.cmd_socket.send_string(f"ERROR: {str(e)}")
                except Exception:
                    pass

    def send_string(self, message: str):
        """Send a raw reply on the command socket (for multi-step commands)."""
        self.cmd_socket.send_string(message)

    def recv_string(self) -> str:
        """Blocking receive on the command socket (for multi-step commands)."""
        return self.cmd_socket.recv_string()

    def publish(self, topic: bytes, payload: bytes):
        """Publish a raw binary payload on the PUB stream."""
        self.pub_socket.send_multipart([topic, payload])

    def stop(self):
        """Signal the serve() loop to exit."""
        self.running = False

    def close(self):
        """Close sockets and terminate the context."""
        try:
            self.cmd_socket.close()
            self.pub_socket.close()
            self.context.term()
            self.logger.info("ZMQ closed")
        except Exception as e:
            self.logger.error(f"ZMQ cleanup error: {e}")
