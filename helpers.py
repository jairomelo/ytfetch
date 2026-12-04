from dotenv import load_dotenv
import os
from googleapiclient.discovery import build

load_dotenv()

def get_youtube_service():
    api_key = os.getenv("YOUTUBE_API_KEY")
    if not api_key:
        raise ValueError("YOUTUBE_API_KEY not found in environment variables.")
    return build("youtube", "v3", developerKey=api_key)

