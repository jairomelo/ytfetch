from helpers import get_youtube_service, save_to_json, strip_url

def get_channel_info(channel_id=None, channel_handle=None, summary=False) -> dict:
    youtube = get_youtube_service()
    if channel_id:
        channel_id = strip_url(channel_id, id_type="channel")
        request = youtube.channels().list(
            part="snippet,statistics",
            id=channel_id
        )
    elif channel_handle:
        channel_handle = strip_url(channel_handle, id_type="channel")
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
    playlist_id = strip_url(playlist_id, id_type="playlist")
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

def _get_comment_replies(comment_id, max_results=100, text_format='plainText', summary=False) -> list:
    if max_results > 100:
        raise ValueError("max_results cannot exceed 100.")
    youtube = get_youtube_service()
    request = youtube.comments().list(
        part="snippet",
        parentId=comment_id,
        maxResults=max_results,
        textFormat=text_format
    )
    response = request.execute()
    
    print(f"Fetched {len(response['items'])} replies for comment ID {comment_id}.")
    
    if summary:
        for item in response["items"]:
            comment = item["snippet"]
            item["summary"] = {
                "author_display_name": comment["authorDisplayName"],
                "authorChannelId": comment.get("authorChannelId", {}).get("value"),
                "text_display": comment["textDisplay"],
                "like_count": comment["likeCount"],
                "published_at": comment["publishedAt"]
            }
    return response["items"]


def get_video_comments(video_id, post_id=None, max_results=100, text_format='plainText', 
                       summary=False, only_replies=False, include_replies=False) -> list:
    
    video_id = strip_url(video_id, id_type="video")
    
    if max_results > 100:
            raise ValueError("max_results cannot exceed 100.")
    
    youtube = get_youtube_service()
    
    request = youtube.commentThreads().list(
        part="snippet",
        videoId=video_id,
        id=post_id,
        maxResults=max_results,
        textFormat=text_format
    )
    response = request.execute()
    if only_replies:
        response["items"] = [item for item in response["items"] if item["snippet"].get("totalReplyCount", 0) > 0]
    
    if include_replies:
        for item in response["items"]:
            if "replies" not in item:
                item["replies"] = _get_comment_replies(item["snippet"]["topLevelComment"]["id"], 
                                                       summary=summary, max_results=max_results, 
                                                       text_format=text_format)

    print(f"Fetched {len(response['items'])} comments for video ID {video_id}.")
    
    if summary:
        for item in response["items"]:
            comment = item["snippet"]["topLevelComment"]["snippet"]
            item["summary"] = {
                "author_display_name": comment["authorDisplayName"],
                "authorChannelId": comment.get("authorChannelId", {}).get("value"),
                "text_display": comment["textDisplay"],
                "like_count": comment["likeCount"],
                "totalReplyCount": item["snippet"].get("totalReplyCount", 0),
                "published_at": comment["publishedAt"]
            }
    return response["items"]

