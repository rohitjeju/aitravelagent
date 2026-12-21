import asyncio
import math
import os
import re
import sys
import time
import logging
from pathlib import Path
from dotenv import load_dotenv
from concurrent.futures import ThreadPoolExecutor
import threading

from telethon import TelegramClient, utils
from telethon.tl.functions.upload import GetFileRequest
from telethon.tl.types import (
    DocumentAttributeFilename,
    InputDocumentFileLocation,
    InputMessagesFilterVideo,
)

logging.getLogger("telethon").setLevel(logging.ERROR)
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

env_path = Path(__file__).resolve().parent / ".env"
load_dotenv(dotenv_path=env_path)

# ==========================================
# CONFIGURATION - REPLACE WITH YOUR DETAILS
# ==========================================
API_ID = int(os.getenv("TELEGRAM_API_ID"))  # Replace with your integer API ID
API_HASH = os.getenv("TELEGRAM_API_HASH")  # Keep the quotes around your API Hash!
DOWNLOAD_FOLDER = os.getenv("DOWNLOAD_FOLDER")
CONNECTIONS_PER_FILE = 8  # Maximizes Telegram Premium download speed
TOTAL_SOCKETS_PER_DC = 8  # Total parallel TCP sockets shared across active videos
CONCURRENT_VIDEOS = 3     # Number of videos
# ==========================================

class SocketPoolDownloader:
    """Shares a fixed pool of MTProto sockets across multiple concurrent video downloads."""

    def __init__(self, client: TelegramClient, max_sockets: int = 8):
        self.client = client
        self.max_sockets = max_sockets
        self.pools_by_dc: dict[int, asyncio.Queue] = {}
        self.all_senders: list = []
        self.dc_locks: dict[int, asyncio.Lock] = {}
        self.active_files: dict[int, tuple[str, int, int]] = {}
        self.total_bytes_downloaded = 0
        self.session_start_time = time.perf_counter()
        self.completed_count = 0
        self.total_videos = 0
        self.print_lock = asyncio.Lock()
        self.executor = ThreadPoolExecutor(max_workers=10)
        self.file_locks: dict[str, threading.Lock] = {}


    async def _get_pool(self, dc_id: int) -> asyncio.Queue:
        if dc_id not in self.dc_locks:
            self.dc_locks[dc_id] = asyncio.Lock()
        async with self.dc_locks[dc_id]:
            if dc_id not in self.pools_by_dc:
                sys.stdout.write(f"\n  -> Building pool of {self.max_sockets} sockets for DC{dc_id}...\n")
                sys.stdout.flush()
                pool = asyncio.Queue()
                count = 0
                if dc_id == self.client.session.dc_id:
                    pool.put_nowait(self.client._sender)
                    count += 1
                while count < self.max_sockets:
                    try:
                        sender = await asyncio.wait_for(
                            self.client._create_exported_sender(dc_id), timeout=15
                        )
                        pool.put_nowait(sender)
                        self.all_senders.append(sender)
                        count += 1
                    except Exception as e:
                        if count > 0:
                            break
                        raise e
                sys.stdout.write(f"  -> DC{dc_id} pool ready ({count} active sockets)\n")
                sys.stdout.flush()
                self.pools_by_dc[dc_id] = pool
        return self.pools_by_dc[dc_id]

    async def _update_status(self):
        async with self.print_lock:
            elapsed = max(time.perf_counter() - self.session_start_time, 0.001)
            total_speed_mb = (self.total_bytes_downloaded / (1024 * 1024)) / elapsed
            parts = []
            for _, (name, done, total) in list(self.active_files.items()):
                pct = (done / total) * 100 if total > 0 else 100.0
                parts.append(f"{name}: {pct:4.1f}%")
            active_str = " | ".join(parts) if parts else "Waiting..."
            line = (
                f"\r[{self.completed_count}/{self.total_videos} done] "
                f"{active_str} | Speed: {total_speed_mb:.2f} MB/s      "
            )
            sys.stdout.write(line[:118])
            sys.stdout.flush()

    async def cleanup(self):
        for sender in self.all_senders:
            try:
                await sender.disconnect()
            except Exception:
                pass
        self.all_senders.clear()
        self.pools_by_dc.clear()

    async def download_video(self, message, file_path: str, filename: str):
        doc = message.media.document
        file_size = doc.size
        dc_id = doc.dc_id
        part_size = 512 * 1024
        total_parts = math.ceil(file_size / part_size)
        short_name = (filename[:14] + "..") if len(filename) > 16 else filename
        self.active_files[message.id] = (short_name, 0, file_size)
        await self._update_status()
        try:
            pool = await self._get_pool(dc_id)
        except Exception:
            await self._fallback_download(message, file_path, file_size, short_name)
            return
        location = InputDocumentFileLocation(
            id=doc.id,
            access_hash=doc.access_hash,
            file_reference=doc.file_reference,
            thumb_size="",
        )
        if file_path not in self.file_locks:
            self.file_locks[file_path] = threading.Lock()
        file_write_lock = self.file_locks[file_path]

        os.makedirs(os.path.dirname(file_path), exist_ok=True)

        f = None
        try:
            if not os.path.exists(file_path):
                f = open(file_path, "wb")
                f.write(b"")
                f.close()
                f = open(file_path, "r+b")
            else:
                f = open(file_path, "r+b")
            if file_size > 0:
                f.seek(file_size - 1)
                f.write(b"\0")
                f.flush()

            chunk_queue = asyncio.Queue()
            for part_idx in range(total_parts):
                chunk_queue.put_nowait(part_idx * part_size)
            file_downloaded = 0
            file_lock = asyncio.Lock()

            async def chunk_worker():
                nonlocal file_downloaded
                while not chunk_queue.empty():
                    try:
                        offset = chunk_queue.get_nowait()
                    except asyncio.QueueEmpty:
                        break
                    
                    sender = await pool.get()
                    result = None
                    success = False
                    retries = 0
                    
                    while not success:
                        try:
                            if not sender.is_connected():
                                await sender.connect()
                            result = await self.client._call(
                                sender,
                                GetFileRequest(location=location, offset=offset, limit=part_size),
                            )
                            success = True
                        except Exception:
                            retries += 1
                            wait_time = min(8, 0.2 * (2 ** (retries - 1)))
                            await asyncio.sleep(wait_time)
                        finally:
                            pool.put_nowait(sender)
                    
                    chunk = result.bytes
                    
                    loop = asyncio.get_running_loop()
                    def write_chunk():
                        with file_write_lock:
                            f.seek(offset)
                            f.write(chunk)
                            f.flush()
                    
                    await loop.run_in_executor(self.executor, write_chunk)

                    async with file_lock:
                        file_downloaded += len(chunk)
                        self.total_bytes_downloaded += len(chunk)
                        self.active_files[message.id] = (short_name, file_downloaded, file_size)
                    await self._update_status()
                    chunk_queue.task_done()

            workers = [asyncio.create_task(chunk_worker()) for _ in range(min(4, total_parts))]
            await asyncio.gather(*workers)
        finally:
            if f:
                f.close()
        self.active_files.pop(message.id, None)
        self.completed_count += 1
        sys.stdout.write(f"\r[Completed {self.completed_count}/{self.total_videos}] {filename:<70}\n")
        sys.stdout.flush()
        await self._update_status()

    async def _fallback_download(self, message, file_path: str, file_size: int, short_name: str):
        file_downloaded = 0
        with open(file_path, "wb") as f:
            async for chunk in self.client.iter_download(message.media.document, request_size=512 * 1024):
                f.write(chunk)
                file_downloaded += len(chunk)
                self.total_bytes_downloaded += len(chunk)
                self.active_files[message.id] = (short_name, file_downloaded, file_size)
                await self._update_status()
        self.active_files.pop(message.id, None)
        self.completed_count += 1
        sys.stdout.write(f"\r[Completed {self.completed_count}/{self.total_videos}] {short_name:<70}\n")
        sys.stdout.flush()

def sanitize_filename(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()

def get_video_filename(message) -> str:
    for attr in message.media.document.attributes:
        if isinstance(attr, DocumentAttributeFilename):
            return sanitize_filename(attr.file_name)
    ext = utils.get_extension(message.media) or ".mp4"
    return f"video_{message.id}{ext}"

def format_channel_handle(entity) -> str:
    username = getattr(entity, "username", None)
    if username:
        return f"@{username}"
    usernames = getattr(entity, "usernames", None)
    if usernames:
        active = [f"@{u.username}" for u in usernames if getattr(u, "active", True)]
        if active:
            return ", ".join(active)
    return "Private Channel (no @username)"

async def main():
    os.makedirs(DOWNLOAD_FOLDER, exist_ok=True)
    client = TelegramClient("premium_session", API_ID, API_HASH)
    await client.start()
    print("\nFetching your subscribed channels...")
    channels = []
    async for dialog in client.iter_dialogs():
        if dialog.is_channel:
            channels.append(dialog)
    if not channels:
        print("No channels found on this account.")
        await client.disconnect()
        return
    print("\n=== Your Subscribed Channels ===")
    for idx, ch in enumerate(channels, start=1):
        handle = format_channel_handle(ch.entity)
        print(f"[{idx}] {ch.name} | {handle} (ID: {ch.id})")
    while True:
        try:
            choice = int(input("\nEnter the number of the channel to download from: "))
            if 1 <= choice <= len(channels):
                selected_channel = channels[choice - 1]
                break
            print("Invalid number. Try again.")
        except ValueError:
            print("Please enter a valid number.")
    handle = format_channel_handle(selected_channel.entity)
    video_search = await client.get_messages(
        selected_channel, limit=0, filter=InputMessagesFilterVideo
    )
    total_videos = video_search.total
    print("\n=== Selected Channel Summary ===")
    print(f"Title        : {selected_channel.name}")
    print(f"Telegram Name: {handle}")
    print(f"Total Videos : {total_videos}")
    if total_videos == 0:
        print("No videos found in this channel.")
        await client.disconnect()
        return
    channel_dir = os.path.join(
        DOWNLOAD_FOLDER, sanitize_filename(selected_channel.name)
    )
    os.makedirs(channel_dir, exist_ok=True)
    downloader = SocketPoolDownloader(client, max_sockets=TOTAL_SOCKETS_PER_DC)
    downloader.total_videos = total_videos
    semaphore = asyncio.Semaphore(CONCURRENT_VIDEOS)
    active_tasks = set()

    async def process_video(msg, fname, fpath):
        async with semaphore:
            await downloader.download_video(msg, fpath, fname)

    try:
        downloader.session_start_time = time.perf_counter()
        async for message in client.iter_messages(
            selected_channel, reverse=True, filter=InputMessagesFilterVideo
        ):
            if message.video:
                filename = f"{message.id}_{get_video_filename(message)}"
                filepath = os.path.join(channel_dir, filename)
                if os.path.exists(filepath) and os.path.getsize(filepath) == message.video.size:
                    downloader.completed_count += 1
                    print(f"[Skipped {downloader.completed_count}/{total_videos}] {filename}")
                    continue
                while len(active_tasks) >= CONCURRENT_VIDEOS:
                    done, active_tasks = await asyncio.wait(
                        active_tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                task = asyncio.create_task(process_video(message, filename, filepath))
                active_tasks.add(task)
        if active_tasks:
            await asyncio.gather(*active_tasks)
    finally:
        await downloader.cleanup()
        await client.disconnect()
    print(f"\n\nDone! Processed {downloader.completed_count}/{total_videos} videos into '{os.path.abspath(channel_dir)}'.")


if __name__ == "__main__":
    asyncio.run(main())

