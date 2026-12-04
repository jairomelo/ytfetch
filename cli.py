import argparse
import sys

from get_data import get_channel_info, get_playlist_items, get_video_comments

def _build_parser():
    parser = argparse.ArgumentParser(prog="ytfetch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    
    p_channel = sub.add_parser("channel", help="Get channel information.")
    p_channel.add_argument("--channel_id", help="The ID of the YouTube channel.")
    p_channel.add_argument("--channel_handle", help="The handle of the YouTube channel.")
    p_channel.add_argument("--summary", action="store_true", help="Return a summary of the channel information.")
    
    p_playlist = sub.add_parser("playlist", help="Get playlist items.")
    p_playlist.add_argument("--playlist_id", required=True, help="The ID of the YouTube playlist to fetch items from.")
    p_playlist.add_argument("--max_results", type=int, default=50, help="The maximum number of results to fetch. Maximum is 50.")
    p_playlist.add_argument("--summary", action="store_true", help="Return a summary of the playlist items.")
    
    p_video = sub.add_parser("video", help="Get video comments.")
    p_video.add_argument("--video_id", required=True, help="The ID of the YouTube video to fetch comments from.")
    p_video.add_argument("--post_id", help="The ID of the specific comment to fetch.")
    p_video.add_argument("--summary", action="store_true", help="Return a summary of the video comments.")
    p_video.add_argument("--only_replies", action="store_true", help="Only return comment threads with at least one reply.")
    p_video.add_argument("--include_replies", action="store_true", help="Include replies to each comment.")
    p_video.add_argument("--max_results", type=int, default=100, help="The maximum number of comment threads to fetch before filtering. Maximum is 100.")
    p_video.add_argument("--text_format", choices=['plainText', 'html'], default='plainText', help="The format of the comment text.")
    
    return parser

def main(argv=None):
    parser = _build_parser()
    args, passthrough = parser.parse_known_args(sys.argv[1:] if argv is None else argv)
    if passthrough:
        print(f"Warning: Unrecognized arguments: {' '.join(passthrough)}", file=sys.stderr)
        return 2

    if args.command == "channel":
        return get_channel_info(args.channel_id, args.channel_handle, args.summary)
    elif args.command == "playlist":
        return get_playlist_items(args.playlist_id, args.max_results, args.summary)
    elif args.command == "video":
        return get_video_comments(args.video_id, args.post_id, args.max_results, args.text_format, args.summary, args.only_replies, args.include_replies)
    return 2

if __name__ == "__main__":
    result = main()
    sys.exit(result if result is None or isinstance(result, (int, str)) else str(result))