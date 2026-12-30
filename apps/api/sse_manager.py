import asyncio
import json
import logging
from typing import Dict, Set

logger = logging.getLogger(__name__)

class SSEManager:
    """
    Manages Server-Sent Events (SSE) connections per project for real-time progress updates.
    """

    def __init__(self):
        self._project_subscribers: Dict[str, Set[asyncio.Queue]] = {}
        self._lock = asyncio.Lock()

    async def subscribe(self, project_id: str) -> asyncio.Queue:
        queue = asyncio.Queue()
        async with self._lock:
            if project_id not in self._project_subscribers:
                self._project_subscribers[project_id] = set()
            self._project_subscribers[project_id].add(queue)
        return queue

    async def unsubscribe(self, project_id: str, queue: asyncio.Queue):
        async with self._lock:
            if project_id in self._project_subscribers:
                self._project_subscribers[project_id].discard(queue)
                if not self._project_subscribers[project_id]:
                    del self._project_subscribers[project_id]

    async def broadcast(self, project_id: str, stage: str, progress: float, message: str, data: dict = None):
        """
        Broadcast progress update to all active SSE subscribers for this project.
        Stages:
        - Downloading
        - Extracting Audio
        - Transcribing
        - Analyzing with Gemini
        - Detecting Faces
        - Tracking
        - Generating Crop
        - Generating Captions
        - Rendering
        - Exporting
        """
        payload = {
            "project_id": project_id,
            "stage": stage,
            "progress": round(progress, 1),
            "message": message,
            "data": data or {}
        }
        json_data = json.dumps(payload)

        async with self._lock:
            subscribers = list(self._project_subscribers.get(project_id, []))

        for queue in subscribers:
            try:
                await queue.put(json_data)
            except Exception as e:
                logger.warning(f"Failed to push SSE to subscriber: {e}")

sse_manager = SSEManager()
