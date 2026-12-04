from helpers import get_youtube_service

def get_channel_info(channel_id=None, channel_handle=None, summary=False) -> dict:
    youtube = get_youtube_service()
    if channel_id:
        request = youtube.channels().list(
            part="snippet,statistics",
            id=channel_id
        )
    elif channel_handle:
        request = youtube.channels().list(
            part="snippet,statistics",
            forHandle=channel_handle
        )
    else:
        raise ValueError("Either channel_id or channel_handle must be provided.")
    response = request.execute()
    if summary:
        return {
            "id": response["items"][0]["id"],
            "title": response["items"][0]["snippet"]["title"],
            "description": response["items"][0]["snippet"]["description"],
            "subscriber_count": response["items"][0]["statistics"]["subscriberCount"],
            "video_count": response["items"][0]["statistics"]["videoCount"],
            "view_count": response["items"][0]["statistics"]["viewCount"]
        }
    return response["items"][0]
    
def get_playlist_items(playlist_id, max_results=50, summary=False) -> list:
    if max_results > 50:
        raise ValueError("max_results cannot exceed 50.")
    youtube = get_youtube_service()
    request = youtube.playlistItems().list(
        part="snippet",
        playlistId=playlist_id,
        maxResults=max_results
    )
    response = request.execute()
    if summary:
        return [
            {
                "id": item["id"],
                "title": item["snippet"]["title"],
                "description": item["snippet"]["description"],
                "published_at": item["snippet"]["publishedAt"],
                "video_id": item["snippet"]["resourceId"]["videoId"]
            }
            for item in response["items"]
        ]
    return response["items"]

def get_video_comments(video_id, post_id=None, max_results=100, text_format='plainText', summary=False) -> list:
    youtube = get_youtube_service()
    request = youtube.commentThreads().list(
        part="snippet",
        videoId=video_id,
        id=post_id,
        maxResults=max_results,
        textFormat=text_format
    )
    response = request.execute()
    if summary:
        return [
            {
                "id": item["id"],
                "author": item["snippet"]["authorDisplayName"],
                "text": item["snippet"]["textDisplay"],
                "published_at": item["snippet"]["publishedAt"]
            }
            for item in response["items"]
        ]
    return response["items"]

