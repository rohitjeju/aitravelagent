import asyncio
import math
import os
import re
import sys
from telethon import TelegramClient, utils
from telethon.tl.types import DocumentAttributeFilename

# Fix for Windows ProactorEventLoop exit errors
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# ==========================================
# CONFIGURATION - REPLACE WITH YOUR DETAILS
# ==========================================
API_ID = 25061264  # Replace with your integer API ID
API_HASH = "bb8a415c39ad175fbbd52f4afeba0693"  # Keep the quotes around your API Hash!
DOWNLOAD_FOLDER = "downloaded_videos"
CONNECTIONS_PER_FILE = 8  # Maximizes Telegram Premium download speed
TOTAL_SOCKETS_PER_DC = 8  # Total parallel TCP sockets shared across active videos
CONCURRENT_VIDEOS = 3     # Number of videos to download at the exact same time
# ==========================================


class ParallelDownloader:
    """Downloads a single Telegram file using multiple parallel connections."""

    def __init__(self, client: TelegramClient, connections: int = 8):
        self.client = client
        self.connections = connections

    async def download_file(self, message, file_path: str):
        media = message.media.document
        file_size = media.size
        part_size = 512 * 1024  # 512 KB chunks (max allowed by Telegram API)
        total_parts = math.ceil(file_size / part_size)

        # Pre-allocate the file on disk
        with open(file_path, "wb") as f:
            if file_size > 0:
                f.seek(file_size - 1)
                f.write(b"\0")

        queue = asyncio.Queue()
        for part_idx in range(total_parts):
            queue.put_nowait(part_idx * part_size)

        downloaded_bytes = 0
        lock = asyncio.Lock()

        async def worker():
            nonlocal downloaded_bytes
            while not queue.empty():
                try:
                    offset = queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

                async for chunk in self.client.iter_download(
                    media,
                    offset=offset,
                    limit=part_size,
                    request_size=part_size,
                ):
                    with open(file_path, "r+b") as f:
                        f.seek(offset)
                        f.write(chunk)
                    offset += len(chunk)

                    async with lock:
                        downloaded_bytes += len(chunk)
                        percent = (downloaded_bytes / file_size) * 100
                        mb_done = downloaded_bytes / (1024 * 1024)
                        mb_total = file_size / (1024 * 1024)
                        print(
                            f"\r  -> Progress: {percent:5.1f}% ({mb_done:.1f}/{mb_total:.1f} MB)",
                            end="",
                            flush=True,
                        )
                queue.task_done()

        workers = [
            asyncio.create_task(worker())
            for _ in range(min(self.connections, total_parts))
        ]
        await asyncio.gather(*workers)
        print()


def sanitize_filename(name: str) -> str:
    # Removes characters illegal in Windows file/folder names
    return re.sub(r'[\\/*?:"<>|]', "_", name).strip()


def get_video_filename(message) -> str:
    for attr in message.media.document.attributes:
        if isinstance(attr, DocumentAttributeFilename):
            return sanitize_filename(attr.file_name)
    ext = utils.get_extension(message.media) or ".mp4"
    return f"video_{message.id}{ext}"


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
        print(f"[{idx}] {ch.name} (ID: {ch.id})")

    while True:
        try:
            choice = int(input("\nEnter the number of the channel to download from: "))
            if 1 <= choice <= len(channels):
                selected_channel = channels[choice - 1]
                break
            print("Invalid number. Try again.")
        except ValueError:
            print("Please enter a valid number.")

    channel_dir = os.path.join(
        DOWNLOAD_FOLDER, sanitize_filename(selected_channel.name)
    )
    os.makedirs(channel_dir, exist_ok=True)

    print(f"\nScanning '{selected_channel.name}' for videos...")
    downloader = ParallelDownloader(client, connections=CONNECTIONS_PER_FILE)
    video_count = 0

    async for message in client.iter_messages(selected_channel, reverse=True):
        if message.video:
            video_count += 1
            filename = f"{message.id}_{get_video_filename(message)}"
            filepath = os.path.join(channel_dir, filename)

            if os.path.exists(filepath) and os.path.getsize(filepath) == message.video.size:
                print(f"[{video_count}] Skipping (already exists): {filename}")
                continue

            print(f"[{video_count}] Downloading: {filename}")
            await downloader.download_file(message, filepath)

    print(f"\nDone! Processed {video_count} videos into '{os.path.abspath(channel_dir)}'.")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())
