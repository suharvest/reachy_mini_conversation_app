"""Qwen-Omni-Realtime handler for Reachy Mini conversation app.

This module provides a WebSocket-based handler for Alibaba's Qwen-Omni-Realtime API,
implementing the same interface as OpenaiRealtimeHandler for seamless switching.
"""

import json
import base64
import random
import asyncio
import logging
from typing import Any, Final, Tuple, Literal, Optional
from pathlib import Path
from datetime import datetime

import cv2
import numpy as np
import gradio as gr
import websockets
from websockets.exceptions import ConnectionClosedError
from fastrtc import AdditionalOutputs, AsyncStreamHandler, wait_for_item, audio_to_int16
from numpy.typing import NDArray
from scipy.signal import resample

from reachy_mini_conversation_app.config import config
from reachy_mini_conversation_app.prompts import get_session_voice, get_session_instructions
from reachy_mini_conversation_app.tools.core_tools import (
    ToolDependencies,
    get_tool_specs,
    dispatch_tool_call,
)


logger = logging.getLogger(__name__)

# Qwen audio specifications
QWEN_INPUT_SAMPLE_RATE: Final[Literal[16000]] = 16000   # Qwen requires 16kHz input
QWEN_OUTPUT_SAMPLE_RATE: Final[Literal[24000]] = 24000  # Qwen outputs 24kHz

# WebSocket endpoints
QWEN_WS_ENDPOINT = "wss://dashscope.aliyuncs.com/api-ws/v1/realtime"
QWEN_WS_ENDPOINT_INTL = "wss://dashscope-intl.aliyuncs.com/api-ws/v1/realtime"


class QwenRealtimeHandler(AsyncStreamHandler):
    """A Qwen-Omni-Realtime handler for fastrtc Stream."""

    def __init__(self, deps: ToolDependencies, gradio_mode: bool = False, instance_path: Optional[str] = None):
        """Initialize the handler."""
        super().__init__(
            expected_layout="mono",
            output_sample_rate=QWEN_OUTPUT_SAMPLE_RATE,
            input_sample_rate=QWEN_INPUT_SAMPLE_RATE,
        )

        self.deps = deps
        self.output_sample_rate = QWEN_OUTPUT_SAMPLE_RATE
        self.input_sample_rate = QWEN_INPUT_SAMPLE_RATE

        self.ws: Optional[websockets.WebSocketClientProtocol] = None
        self.output_queue: "asyncio.Queue[Tuple[int, NDArray[np.int16]] | AdditionalOutputs]" = asyncio.Queue()

        self.last_activity_time = asyncio.get_event_loop().time()
        self.start_time = asyncio.get_event_loop().time()
        self.is_idle_tool_call = False
        self.gradio_mode = gradio_mode
        self.instance_path = instance_path

        self._key_source: Literal["env", "textbox"] = "env"
        self._provided_api_key: str | None = None

        # Debouncing for partial transcripts
        self.partial_transcript_task: asyncio.Task[None] | None = None
        self.partial_transcript_sequence: int = 0
        self.partial_debounce_delay = 0.5

        # Internal lifecycle flags
        self._shutdown_requested: bool = False
        self._connected_event: asyncio.Event = asyncio.Event()

        # Receive task for handling incoming messages
        self._receive_task: Optional[asyncio.Task] = None

    def copy(self) -> "QwenRealtimeHandler":
        """Create a copy of the handler."""
        return QwenRealtimeHandler(self.deps, self.gradio_mode, self.instance_path)

    async def apply_personality(self, profile: str | None) -> str:
        """Apply a new personality (profile) at runtime."""
        try:
            from reachy_mini_conversation_app.config import config as _config
            from reachy_mini_conversation_app.config import set_custom_profile

            set_custom_profile(profile)
            logger.info("Set custom profile to %r", profile)

            try:
                instructions = get_session_instructions()
                voice = get_session_voice()
            except BaseException as e:
                logger.error("Failed to resolve personality content: %s", e)
                return f"Failed to apply personality: {e}"

            if self.ws is not None:
                try:
                    await self._send_session_update(instructions, voice)
                    logger.info("Applied personality via live update: %s", profile or "built-in default")
                except Exception as e:
                    logger.warning("Live update failed: %s", e)

                try:
                    await self._restart_session()
                    return "Applied personality and restarted realtime session."
                except Exception as e:
                    logger.warning("Failed to restart session after apply: %s", e)
                    return "Applied personality. Will take effect on next connection."
            else:
                return "Applied personality. Will take effect on next connection."
        except Exception as e:
            logger.error("Error applying personality '%s': %s", profile, e)
            return f"Failed to apply personality: {e}"

    async def _send_session_update(self, instructions: str, voice: str) -> None:
        """Send session.update message to Qwen."""
        if self.ws is None:
            return

        # Map OpenAI voice names to Qwen voice names if needed
        qwen_voice = self._map_voice_to_qwen(voice)

        session_update = {
            "type": "session.update",
            "session": {
                "modalities": ["text", "audio"],
                "voice": qwen_voice,
                "input_audio_format": "pcm16",
                "output_audio_format": "pcm16",
                "instructions": instructions,
                "turn_detection": {
                    "type": "server_vad",
                    "threshold": 0.6,
                    "silence_duration_ms": 1200,
                    "prefix_padding_ms": 300,
                },
                "tools": self._convert_tools_to_qwen_format(),
                "tool_choice": "auto",
            },
        }

        await self.ws.send(json.dumps(session_update))
        logger.debug("Sent session.update to Qwen")

    def _map_voice_to_qwen(self, voice: str) -> str:
        """Map voice name to Qwen-compatible voice."""
        # Qwen voices: Cherry, Serena, Ethan, Chelsie, etc.
        # Use config voice or default to Cherry
        return config.QWEN_VOICE or "Cherry"

    def _convert_tools_to_qwen_format(self) -> list:
        """Convert OpenAI tool specs to Qwen format."""
        # Qwen uses the same format as OpenAI for function calling
        return get_tool_specs()

    async def _emit_debounced_partial(self, transcript: str, sequence: int) -> None:
        """Emit partial transcript after debounce delay."""
        try:
            await asyncio.sleep(self.partial_debounce_delay)
            if self.partial_transcript_sequence == sequence:
                await self.output_queue.put(AdditionalOutputs({"role": "user_partial", "content": transcript}))
                logger.debug(f"Debounced partial emitted: {transcript}")
        except asyncio.CancelledError:
            logger.debug("Debounced partial cancelled")
            raise

    async def start_up(self) -> None:
        """Start the handler with connection retries."""
        dashscope_api_key = config.DASHSCOPE_API_KEY

        if self.gradio_mode and not dashscope_api_key:
            await self.wait_for_args()
            args = list(self.latest_args)
            textbox_api_key = args[3] if len(args) > 3 and len(args[3]) > 0 else None
            if textbox_api_key is not None:
                dashscope_api_key = textbox_api_key
                self._key_source = "textbox"
                self._provided_api_key = textbox_api_key
            else:
                dashscope_api_key = config.DASHSCOPE_API_KEY

        if not dashscope_api_key or not dashscope_api_key.strip():
            logger.warning("DASHSCOPE_API_KEY missing. Proceeding with placeholder (tests/offline).")
            dashscope_api_key = "DUMMY"

        self.api_key = dashscope_api_key

        max_attempts = 3
        for attempt in range(1, max_attempts + 1):
            try:
                await self._run_realtime_session()
                return
            except ConnectionClosedError as e:
                logger.warning("Qwen websocket closed unexpectedly (attempt %d/%d): %s", attempt, max_attempts, e)
                if attempt < max_attempts:
                    base_delay = 2 ** (attempt - 1)
                    jitter = random.uniform(0, 0.5)
                    delay = base_delay + jitter
                    logger.info("Retrying in %.1f seconds...", delay)
                    await asyncio.sleep(delay)
                    continue
                raise
            except Exception as e:
                logger.error("Qwen session failed: %s", e)
                if attempt < max_attempts:
                    await asyncio.sleep(2)
                    continue
                raise
            finally:
                self.ws = None
                try:
                    self._connected_event.clear()
                except Exception:
                    pass

    async def _restart_session(self) -> None:
        """Force-close and restart the session."""
        try:
            if self.ws is not None:
                try:
                    await self.ws.close()
                except Exception:
                    pass
                finally:
                    self.ws = None

            if self._receive_task is not None:
                self._receive_task.cancel()
                try:
                    await self._receive_task
                except asyncio.CancelledError:
                    pass
                self._receive_task = None

            try:
                self._connected_event.clear()
            except Exception:
                pass

            asyncio.create_task(self._run_realtime_session(), name="qwen-realtime-restart")

            try:
                await asyncio.wait_for(self._connected_event.wait(), timeout=5.0)
                logger.info("Qwen realtime session restarted and connected.")
            except asyncio.TimeoutError:
                logger.warning("Qwen session restart timed out; continuing in background.")
        except Exception as e:
            logger.warning("_restart_session failed: %s", e)

    async def _run_realtime_session(self) -> None:
        """Establish and manage a single realtime session with Qwen."""
        model = config.QWEN_MODEL_NAME
        uri = f"{QWEN_WS_ENDPOINT}?model={model}"

        headers = {
            "Authorization": f"Bearer {self.api_key}",
        }

        logger.info("Connecting to Qwen Realtime API: %s", uri)

        try:
            async with websockets.connect(
                uri,
                additional_headers=headers,
                ping_interval=20,
                ping_timeout=20,
            ) as ws:
                self.ws = ws

                # Send initial session configuration
                await self._send_session_update(
                    get_session_instructions(),
                    get_session_voice(),
                )

                logger.info(
                    "Qwen realtime session initialized with profile=%r voice=%r",
                    getattr(config, "REACHY_MINI_CUSTOM_PROFILE", None),
                    config.QWEN_VOICE,
                )

                self._connected_event.set()

                # Start receiving messages
                async for message in ws:
                    if self._shutdown_requested:
                        break

                    try:
                        event = json.loads(message)
                        await self._handle_event(event)
                    except json.JSONDecodeError as e:
                        logger.error("Failed to parse Qwen event: %s", e)

        except websockets.exceptions.InvalidStatusCode as e:
            logger.error("Qwen WebSocket connection failed with status %s: %s", e.status_code, e)
            raise
        except Exception as e:
            logger.error("Qwen WebSocket error: %s", e)
            raise

    async def _handle_event(self, event: dict) -> None:
        """Handle incoming events from Qwen."""
        event_type = event.get("type", "")
        logger.debug(f"Qwen event: {event_type}")

        # Speech detection events
        if event_type == "input_audio_buffer.speech_started":
            if hasattr(self, "_clear_queue") and callable(self._clear_queue):
                self._clear_queue()
            if self.deps.head_wobbler is not None:
                self.deps.head_wobbler.reset()
            self.deps.movement_manager.set_listening(True)
            logger.debug("User speech started")

        elif event_type == "input_audio_buffer.speech_stopped":
            self.deps.movement_manager.set_listening(False)
            logger.debug("User speech stopped")

        # Response lifecycle
        elif event_type in ("response.audio.done", "response.done"):
            logger.debug("Response completed")

        elif event_type == "response.created":
            logger.debug("Response created")

        # Partial transcription
        elif event_type == "conversation.item.input_audio_transcription.partial":
            transcript = event.get("transcript", "")
            logger.debug(f"User partial transcript: {transcript}")

            self.partial_transcript_sequence += 1
            current_sequence = self.partial_transcript_sequence

            if self.partial_transcript_task and not self.partial_transcript_task.done():
                self.partial_transcript_task.cancel()
                try:
                    await self.partial_transcript_task
                except asyncio.CancelledError:
                    pass

            self.partial_transcript_task = asyncio.create_task(
                self._emit_debounced_partial(transcript, current_sequence)
            )

        # Complete transcription
        elif event_type == "conversation.item.input_audio_transcription.completed":
            transcript = event.get("transcript", "")
            logger.debug(f"User transcript: {transcript}")

            if self.partial_transcript_task and not self.partial_transcript_task.done():
                self.partial_transcript_task.cancel()
                try:
                    await self.partial_transcript_task
                except asyncio.CancelledError:
                    pass

            await self.output_queue.put(AdditionalOutputs({"role": "user", "content": transcript}))

        # Assistant transcript
        elif event_type in ("response.audio_transcript.done", "response.output_audio_transcript.done"):
            transcript = event.get("transcript", "")
            logger.debug(f"Assistant transcript: {transcript}")
            await self.output_queue.put(AdditionalOutputs({"role": "assistant", "content": transcript}))

        # Audio delta (streaming audio output)
        elif event_type in ("response.audio.delta", "response.output_audio.delta"):
            delta = event.get("delta", "")
            if delta:
                if self.deps.head_wobbler is not None:
                    self.deps.head_wobbler.feed(delta)

                self.last_activity_time = asyncio.get_event_loop().time()

                audio_bytes = base64.b64decode(delta)
                audio_array = np.frombuffer(audio_bytes, dtype=np.int16).reshape(1, -1)
                await self.output_queue.put((self.output_sample_rate, audio_array))

        # Function call
        elif event_type == "response.function_call_arguments.done":
            await self._handle_function_call(event)

        # Error handling
        elif event_type == "error":
            error = event.get("error", {})
            msg = error.get("message", str(error) if error else "unknown error")
            code = error.get("code", "")

            logger.error("Qwen realtime error [%s]: %s", code, msg)

            if code not in ("input_audio_buffer_commit_empty", "conversation_already_has_active_response"):
                await self.output_queue.put(
                    AdditionalOutputs({"role": "assistant", "content": f"[error] {msg}"})
                )

        # Session events
        elif event_type == "session.created":
            logger.info("Qwen session created")

        elif event_type == "session.updated":
            logger.info("Qwen session updated successfully")

    async def _handle_function_call(self, event: dict) -> None:
        """Handle function call from Qwen."""
        tool_name = event.get("name")
        args_json_str = event.get("arguments", "{}")
        call_id = event.get("call_id")

        if not isinstance(tool_name, str):
            logger.error("Invalid tool call: tool_name=%s", tool_name)
            return

        logger.info("Tool call: %s", tool_name)

        try:
            tool_result = await dispatch_tool_call(tool_name, args_json_str, self.deps)
            logger.debug("Tool '%s' executed successfully", tool_name)
            logger.debug("Tool result: %s", tool_result)
        except Exception as e:
            logger.error("Tool '%s' failed: %s", tool_name, e)
            tool_result = {"error": str(e)}

        # Send tool result back to Qwen
        if isinstance(call_id, str) and self.ws is not None:
            await self.ws.send(json.dumps({
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": call_id,
                    "output": json.dumps(tool_result),
                },
            }))

        # Send to UI
        await self.output_queue.put(
            AdditionalOutputs({
                "role": "assistant",
                "content": json.dumps(tool_result),
                "metadata": {"title": f"Used tool {tool_name}", "status": "done"},
            })
        )

        # Handle camera tool with image
        if tool_name == "camera" and "b64_im" in tool_result:
            b64_im = tool_result["b64_im"]
            if not isinstance(b64_im, str):
                b64_im = str(b64_im)

            # Send image to Qwen
            if self.ws is not None:
                await self.ws.send(json.dumps({
                    "type": "input_image_buffer.append",
                    "image": f"data:image/jpeg;base64,{b64_im}",
                }))
                logger.info("Added camera image to Qwen conversation")

            # Send image to UI
            if self.deps.camera_worker is not None:
                np_img = self.deps.camera_worker.get_latest_frame()
                if np_img is not None:
                    rgb_frame = cv2.cvtColor(np_img, cv2.COLOR_BGR2RGB)
                else:
                    rgb_frame = None
                img = gr.Image(value=rgb_frame)

                await self.output_queue.put(
                    AdditionalOutputs({"role": "assistant", "content": img})
                )

        # Request response if not idle tool call
        if self.is_idle_tool_call:
            self.is_idle_tool_call = False
        else:
            if self.ws is not None:
                await self.ws.send(json.dumps({
                    "type": "response.create",
                    "response": {
                        "instructions": "Use the tool result just returned and answer concisely in speech.",
                    },
                }))

        # Reset head wobbler after tool call
        if self.deps.head_wobbler is not None:
            self.deps.head_wobbler.reset()

    async def receive(self, frame: Tuple[int, NDArray[np.int16]]) -> None:
        """Receive audio frame from microphone and send to Qwen."""
        if not self.ws:
            return

        input_sample_rate, audio_frame = frame

        # Reshape if needed
        if audio_frame.ndim == 2:
            if audio_frame.shape[1] > audio_frame.shape[0]:
                audio_frame = audio_frame.T
            if audio_frame.shape[1] > 1:
                audio_frame = audio_frame[:, 0]

        # Resample to 16kHz if needed (Qwen requires 16kHz)
        if input_sample_rate != QWEN_INPUT_SAMPLE_RATE:
            num_samples = int(len(audio_frame) * QWEN_INPUT_SAMPLE_RATE / input_sample_rate)
            audio_frame = resample(audio_frame, num_samples)

        # Cast to int16
        audio_frame = audio_to_int16(audio_frame)

        # Send to Qwen
        try:
            audio_b64 = base64.b64encode(audio_frame.tobytes()).decode("utf-8")
            await self.ws.send(json.dumps({
                "type": "input_audio_buffer.append",
                "audio": audio_b64,
            }))
        except Exception as e:
            logger.debug("Dropping audio frame: connection not ready (%s)", e)

    async def emit(self) -> Tuple[int, NDArray[np.int16]] | AdditionalOutputs | None:
        """Emit audio frame to speaker."""
        # Handle idle
        idle_duration = asyncio.get_event_loop().time() - self.last_activity_time
        if idle_duration > 15.0 and self.deps.movement_manager.is_idle():
            try:
                await self.send_idle_signal(idle_duration)
            except Exception as e:
                logger.warning("Idle signal skipped (connection closed?): %s", e)
                return None

            self.last_activity_time = asyncio.get_event_loop().time()

        return await wait_for_item(self.output_queue)

    async def shutdown(self) -> None:
        """Shutdown the handler."""
        self._shutdown_requested = True

        if self.partial_transcript_task and not self.partial_transcript_task.done():
            self.partial_transcript_task.cancel()
            try:
                await self.partial_transcript_task
            except asyncio.CancelledError:
                pass

        if self._receive_task is not None:
            self._receive_task.cancel()
            try:
                await self._receive_task
            except asyncio.CancelledError:
                pass

        if self.ws:
            try:
                await self.ws.close()
            except ConnectionClosedError as e:
                logger.debug(f"Connection already closed during shutdown: {e}")
            except Exception as e:
                logger.debug(f"ws.close() ignored: {e}")
            finally:
                self.ws = None

        while not self.output_queue.empty():
            try:
                self.output_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    def format_timestamp(self) -> str:
        """Format current timestamp."""
        loop_time = asyncio.get_event_loop().time()
        elapsed_seconds = loop_time - self.start_time
        dt = datetime.now()
        return f"[{dt.strftime('%Y-%m-%d %H:%M:%S')} | +{elapsed_seconds:.1f}s]"

    async def get_available_voices(self) -> list[str]:
        """Return available Qwen voices."""
        # Qwen voice list
        return [
            "Cherry",
            "Serena",
            "Ethan",
            "Chelsie",
            "Phoenix",
            "Koda",
            "Willow",
            "River",
        ]

    async def send_idle_signal(self, idle_duration: float) -> None:
        """Send idle signal to Qwen."""
        logger.debug("Sending idle signal")
        self.is_idle_tool_call = True

        timestamp_msg = f"[Idle time update: {self.format_timestamp()} - No activity for {idle_duration:.1f}s] You've been idle for a while. Feel free to get creative - dance, show an emotion, look around, do nothing, or just be yourself!"

        if not self.ws:
            logger.debug("No connection, cannot send idle signal")
            return

        await self.ws.send(json.dumps({
            "type": "conversation.item.create",
            "item": {
                "type": "message",
                "role": "user",
                "content": [{"type": "input_text", "text": timestamp_msg}],
            },
        }))

        await self.ws.send(json.dumps({
            "type": "response.create",
            "response": {
                "instructions": "You MUST respond with function calls only - no speech or text. Choose appropriate actions for idle behavior.",
                "tool_choice": "required",
            },
        }))
