import os
import subprocess

base_dir = "mock-tube/public"
os.makedirs(f"{base_dir}/playlists", exist_ok=True)
os.makedirs(f"{base_dir}/videos", exist_ok=True)
os.makedirs(f"{base_dir}/slow", exist_ok=True)

def create_slow_video(name):
    """A clip big enough that a throttled fetch of it takes real seconds.

    Every other fixture here is 2 KB and lands in milliseconds, which is
    correct for "did this file arrive" and useless for "is this still running
    when I look". Job-control tests need a transfer that is provably in flight,
    so this one is big and nginx serves it at a capped rate.
    """
    path = f"{base_dir}/slow/{name}"
    if not os.path.exists(path):
        print(f"Creating slow/{name}...")
        # testsrc rather than a flat colour: a black frame compresses to a
        # few kilobytes no matter how long it runs, which would defeat the
        # point of a fixture whose whole purpose is to take real seconds.
        subprocess.run(
            ["ffmpeg", "-f", "lavfi", "-i", "testsrc=size=640x480:rate=30",
             "-t", "30", "-c:v", "libx264", "-pix_fmt", "yuv420p",
             "-b:v", "900k", path, "-y"],
            capture_output=True,
            check=True,
        )


def create_video(name):
    path = f"{base_dir}/videos/{name}"
    if not os.path.exists(path):
        print(f"Creating {name}...")
        subprocess.run(["ffmpeg", "-f", "lavfi", "-i", "color=c=black:s=16x16:d=1", "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", path, "-y"], capture_output=True)

def create_rss(name, title, videos, skip_videos=None, slow=None):
    """Writes one feed.

    `slow` names the videos served from the throttled path rather than the
    ordinary one, so a feed can hold both: a job-control test needs a video it
    can watch transferring and a second one that merely has to be indexed, and
    the second does not need to be slow because it never gets far enough to
    transfer anything.
    """
    if skip_videos is None:
        skip_videos = set()
    if slow is None:
        slow = set()
    path = f"{base_dir}/playlists/{name}"
    items = ""
    for i, vid in enumerate(videos):
        prefix = "slow/" if vid in slow else "videos/"
        if vid not in skip_videos:
            if prefix == "slow/":
                create_slow_video(vid)
            else:
                create_video(vid)
        # The real size on disk, not a constant: yt-dlp sizes its progress
        # bar from the enclosure, and a slow fixture with a 2 KB length would
        # report a total it can never reach. A file that was deliberately not
        # created keeps the old default, so the fixtures that test a 404 are
        # not changed by this.
        media = f"{base_dir}/{prefix}{vid}"
        length = os.path.getsize(media) if os.path.exists(media) else 2237
        items += f"""
  <item>
    <title>{vid} - {title}</title>
    <link>https://mock-tube/{prefix}{vid}</link>
    <enclosure url="https://mock-tube/{prefix}{vid}" length="{length}" type="video/mp4" />
  </item>"""
    
    content = f"""<?xml version="1.0" encoding="UTF-8" ?>
<rss version="2.0">
<channel>
  <title>{title}</title>
  <link>https://mock-tube/playlists/{name}?list=1</link>
  <description>Mock for {title}</description>{items}
</channel>
</rss>"""
    with open(path, "w") as f:
        f.write(content)

# Suite 1: Dup Test (2 identical items)
create_rss("dup-test-1.rss", "Dup Test", ["video-dup.mp4", "video-dup.mp4"])

# Suite 2: Dup Test 2 (1 item overlapping)
create_rss("dup-test-2.rss", "Dup Test 2", ["video-dup.mp4"])

# Job control: one video served slowly, so a test can act on it while it runs,
# and an ordinary one beside it. The second only has to be indexed — it is
# there to be queued behind the first and cancelled before it starts, and a
# second megabyte of fixture to download nothing with is not worth keeping.
create_rss(
    "slow-playlist.rss",
    "Slow Transfer",
    ["video-slow.mp4", "video-slow-2.mp4"],
    slow={"video-slow.mp4"},
)

# TC-16.5: a feed nginx serves slowly (see nginx.conf), so its listing can be
# caught while it runs. The videos are Suite 4's; only the feed has to be slow.
create_rss("slow-listing.rss", "Slow Listing", [f"video-big-{i}.mp4" for i in range(1, 18)])

# Suite 3: E7 Shorts
create_rss("e7-shorts.rss", "E7 Shorts", ["video-e7-1.mp4", "video-e7-2.mp4"])

# Suite 4: Screen recordings (17 items)
create_rss("big-playlist.rss", "Screen recordings", [f"video-big-{i}.mp4" for i in range(1, 18)])

# Suite 7: Engineering Stuff
create_rss("engineering-playlist.rss", "Engineering Stuff", ["video-engineering.mp4"])

# Suite 11: Failed Playlist Bootstrap (Empty playlist to simulate missing items)
create_rss("failed-playlist.rss", "Failed Playlist", [])

# Single videos for Suite 6
create_video("video-single.mp4")

# Other potentially needed videos
create_video("video-public.mp4")
create_video("video-unlisted.mp4")

# Suite 13: Private First Item (first video is 404, simulates private/deleted)
# NOTE: video-nonexistent.mp4 is intentionally NOT created — its 404 response
# is what causes yt-dlp to fail on it, simulating a private/deleted video.
create_rss("private-first-item.rss", "Private First Item Playlist", ["video-nonexistent.mp4", "video-public.mp4", "video-unlisted.mp4"], skip_videos={"video-nonexistent.mp4"})

# Suite 14: Start/End incremental shift updates.
# Only the v1 states are committed. The E2E suite rewrites each RSS mid-run
# (prepend for Start, append/delete for End) and restores v1 afterwards, so
# the same playlist URL is observed shifting under the updater — which is
# exactly the scenario static fixtures cannot express.
SHIFT_BASE = [f"video-shift-s{i:02d}.mp4" for i in range(1, 11)]

# TC-14.1/14.2: Start playlist, 10 items; the test prepends 3.
create_rss("start-shift.rss", "Shift Startcast", SHIFT_BASE)

# TC-14.3/14.4: Start playlist, 10 items; the test prepends 12 (more than the
# chunk size of 10), so the first chunk is all-new and the anchor only
# appears in the second chunk.
create_rss("start-shift-big.rss", "Shift Startcast Big", SHIFT_BASE)

# TC-14.5/14.6/14.7: End playlist, 11 items; the test appends 10 (mirroring a
# real 11 -> 21 catch-up) and then deletes 2 from the head.
create_rss(
    "end-append.rss",
    "Shift Endcast",
    [f"video-shift-e{i:02d}.mp4" for i in range(1, 12)],
)

# All videos the Suite 14 v2/v3 states reference. create_video is a no-op for
# files that already exist, so re-running this script is safe.
for _vid in (
    [f"video-shift-n{i:02d}.mp4" for i in range(1, 4)]
    + [f"video-shift-m{i:02d}.mp4" for i in range(1, 13)]
    + [f"video-shift-e{i:02d}.mp4" for i in range(12, 22)]
):
    create_video(_vid)

# Suite 18: X posts. mock-tube also answers as x.com and api.x.com (see
# nginx.conf and the network aliases in docker-compose.test.yml), so yt-dlp's
# own Twitter extractor runs against these canned GraphQL answers. Each post
# is the shape yt-dlp gets for a real one: a guest token, then
# TweetResultByRestId with the post's media under legacy.extended_entities.
# Every video of a post comes back with the post's own webpage_url, which is
# the case yt-diff keys as <post>/video/<n>.
import json

X_USER = {"name": "Mock Poster", "screen_name": "mockposter", "id_str": "1000000000000000001"}


def create_x_video(name, seconds):
    """A clip whose length tells which video of a post was downloaded."""
    path = f"{base_dir}/videos/{name}"
    if not os.path.exists(path):
        print(f"Creating {name}...")
        subprocess.run(
            ["ffmpeg", "-f", "lavfi", "-i", f"color=c=black:s=16x16:d={seconds}",
             "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p", path, "-y"],
            capture_output=True,
            check=True,
        )


def x_video(media_id, name, seconds):
    create_x_video(name, seconds)
    return {
        "id_str": media_id,
        "type": "video",
        "video_info": {
            "duration_millis": seconds * 1000,
            "variants": [{
                "content_type": "video/mp4",
                "bitrate": 256000,
                "url": f"https://mock-tube/videos/{name}",
            }],
        },
    }


def x_photo(media_id):
    # No media_url: nothing ever fetches it, and yt-dlp skips photos anyway.
    return {"id_str": media_id, "type": "photo"}


def create_x_post(tweet_id, text, media):
    os.makedirs(f"{base_dir}/x/tweets", exist_ok=True)
    answer = {"data": {"tweetResult": {"result": {
        "__typename": "Tweet",
        "rest_id": tweet_id,
        "core": {"user_results": {"result": {"legacy": X_USER}}},
        "views": {"count": "42"},
        "legacy": {
            "id_str": tweet_id,
            "full_text": text,
            "created_at": "Sat Dec 12 10:00:00 +0000 2026",
            "user_id_str": X_USER["id_str"],
            "favorite_count": 3,
            "retweet_count": 1,
            "reply_count": 0,
            "possibly_sensitive": False,
            "entities": {"hashtags": [], "urls": []},
            "extended_entities": {"media": media},
        },
    }}}}
    with open(f"{base_dir}/x/tweets/{tweet_id}.json", "w") as f:
        json.dump(answer, f, indent=2)
        f.write("\n")


# Three videos with a photo between the first two: yt-dlp numbers videos only,
# so the photo must not shift /video/2 and /video/3.
create_x_post(
    "2000000000000000002",
    "Three clips from the bench",
    [
        x_video("3000000000000000021", "x-multi-1.mp4", 1),
        x_photo("3000000000000000020"),
        x_video("3000000000000000022", "x-multi-2.mp4", 2),
        x_video("3000000000000000023", "x-multi-3.mp4", 3),
    ],
)

# One video and a photo: an ordinary post, which keeps its bare URL as its key.
create_x_post(
    "2000000000000000001",
    "One clip from the bench",
    [x_video("3000000000000000011", "x-single.mp4", 1), x_photo("3000000000000000010")],
)

print("Done.")
