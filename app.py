import streamlit as st
import csv
import os
import re
import time
import subprocess
import asyncio
import sys
from bs4 import BeautifulSoup
import zipfile
from io import BytesIO
import json

# Fix for Windows asyncio (kept for local testing, irrelevant on Linux Cloud but harmless)
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

# Try to import playwright and handle browser installation for Streamlit Cloud
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    st.error("Playwright not found. Please ensure it is in requirements.txt")
    sync_playwright = None

def ensure_playwright_browsers():
    if not sync_playwright: return
    try:
        # Check if chromium is installed
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            browser.close()
    except Exception:
        # If launch fails, install chromium
        with st.spinner("Setting up browser environment... This may take a minute on first run."):
            subprocess.run([sys.executable, "-m", "playwright", "install", "chromium"], check=True)

# --- Page Config ---
st.set_page_config(
    page_title="SpotScrap - Spotify Downloader",
    page_icon="🎵",
    layout="centered"
)

# Run browser check
ensure_playwright_browsers()

# --- Custom Styling ---
st.markdown("""
    <style>
    .main {
        background-color: #121212;
        color: #FFFFFF;
    }
    .stButton>button {
        background-color: #1DB954;
        color: white;
        border-radius: 20px;
        padding: 10px 24px;
        border: none;
        font-weight: bold;
    }
    .stButton>button:hover {
        background-color: #1ed760;
        color: white;
    }
    </style>
    """, unsafe_allow_html=True)

# --- Logic Functions ---

def clean_text(text):
    if not text: return ""
    return " ".join(text.split())

def extract_tracks_from_html_content(html):
    """Robust extraction engine that can handle both local HTML files and live JSON state."""
    soup = BeautifulSoup(html, 'html.parser')
    
    playlist_title = "Playlist"
    h1 = soup.find('h1')
    if h1: playlist_title = clean_text(h1.get_text())
    
    all_tracks = []
    
    # Method A: JSON state extraction
    initial_state_tag = soup.find('script', id='initial-state')
    if initial_state_tag:
        try:
            state_json = json.loads(initial_state_tag.string)
            def find_tracks(obj):
                if isinstance(obj, dict):
                    if obj.get('type') == 'track' and 'name' in obj:
                        artists = ", ".join([a.get('name', '') for a in obj.get('artists', []) if isinstance(a, dict)])
                        album = obj.get('album', {}).get('name', 'N/A') if isinstance(obj.get('album'), dict) else 'N/A'
                        return [{
                            "Track Name": clean_text(obj['name']),
                            "Artists": clean_text(artists),
                            "Album": clean_text(album),
                            "URL": obj.get('uri', '')
                        }]
                    res = []
                    for v in obj.values(): res.extend(find_tracks(v))
                    return res
                elif isinstance(obj, list):
                    res = []
                    for i in obj: res.extend(find_tracks(i))
                    return res
                return []
            all_tracks = find_tracks(state_json)
        except: pass

    # Method B: DOM extraction (fallback)
    if not all_tracks:
        rows = soup.find_all(['div', 'tr'], {'data-testid': re.compile(r'tracklist-row|track-row')})
        if not rows: rows = soup.find_all(['div', 'tr'], {'role': 'row'})
        for row in rows:
            title_link = row.find('a', href=re.compile(r'/track/'))
            if not title_link: continue
            name = clean_text(title_link.get_text())
            artist_links = row.find_all('a', href=re.compile(r'/artist/'))
            artists = ", ".join([clean_text(a.get_text()) for a in artist_links])
            album_link = row.find('a', href=re.compile(r'/album/'))
            album = clean_text(album_link.get_text()) if album_link else "N/A"
            if name and name.lower() != "title":
                all_tracks.append({"Track Name": name, "Artists": artists, "Album": album})

    # De-duplicate
    unique_tracks = []
    seen = set()
    for t in all_tracks:
        if not t['Track Name']: continue
        key = (t['Track Name'].lower(), t['Artists'].lower())
        if key not in seen:
            unique_tracks.append(t)
            seen.add(key)
    
    return playlist_title, unique_tracks

def scrape_tracks_from_url(url):
    """Uses Playwright to fetch tracks by extracting Spotify's internal JSON state."""
    if not sync_playwright:
        return None, None

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
            viewport={'width': 1280, 'height': 800}
        )
        page = context.new_page()
        page.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined})")
        
        try:
            page.goto(url, wait_until="networkidle")
            time.sleep(5)
            # Basic scroll
            page.evaluate("window.scrollBy(0, 5000)")
            time.sleep(2)
            content = page.content()
            browser.close()
            return extract_tracks_from_html_content(content)
        except Exception as e:
            st.error(f"Error scraping URL: {e}")
            if browser: browser.close()
            return None, None

def download_track(track, output_dir):
    query = f"{track['Track Name']} by {track['Artists']} official audio"
    command = [
        "yt-dlp", "--extract-audio", "--audio-format", "mp3",
        "--output", f"{output_dir}/%(title)s.%(ext)s",
        "--no-playlist", f"ytsearch1:{query}"
    ]
    try:
        subprocess.run(command, check=True, capture_output=True)
        return True
    except:
        return False

def run_bulk_download(tracks_to_download, playlist_title):
    progress_bar = st.progress(0)
    status_text = st.empty()
    tmp_dir = f"downloads_{int(time.time())}"
    if not os.path.exists(tmp_dir): os.makedirs(tmp_dir)
    
    for i, track in enumerate(tracks_to_download):
        status_text.text(f"Downloading {i+1}/{len(tracks_to_download)}: {track['Track Name']}...")
        download_track(track, tmp_dir)
        progress_bar.progress((i + 1) / len(tracks_to_download))
    
    status_text.text("Creating ZIP archive...")
    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, "a", zipfile.ZIP_DEFLATED, False) as zip_file:
        for file in os.listdir(tmp_dir):
            file_path = os.path.join(tmp_dir, file)
            if os.path.isfile(file_path):
                zip_file.write(file_path, file)
    
    st.success(f"Successfully processed {len(tracks_to_download)} tracks!")
    st.download_button(
        label="💾 Download ZIP File",
        data=zip_buffer.getvalue(),
        file_name=f"{playlist_title}.zip",
        mime="application/zip"
    )
    # Cleanup
    for file in os.listdir(tmp_dir):
        os.remove(os.path.join(tmp_dir, file))
    os.rmdir(tmp_dir)

# --- UI Layout ---
st.title("🎵 SpotScrap")
st.subheader("Method 1: Enter Spotify URL")
url_input = st.text_input("Playlist URL", placeholder="https://open.spotify.com/playlist/...")

if st.button("Extract from URL"):
    if url_input:
        with st.spinner("Capturing from Spotify..."):
            title, tracks = scrape_tracks_from_url(url_input)
            if tracks:
                st.session_state['tracks'] = tracks
                st.session_state['playlist_title'] = title
            else:
                st.error("Extraction failed. Please try Method 2 below.")
    else:
        st.warning("Please enter a URL.")

st.divider()
st.subheader("Method 2: Upload saved HTML file (100% Precise)")
st.info("💡 **How to save:** Open the playlist in your browser, scroll to the bottom, Save as 'Webpage, HTML only'.")
uploaded_file = st.file_uploader("Upload Spotify Playlist HTML", type=["html", "htm"])

if st.button("Extract from Uploaded File"):
    if uploaded_file:
        with st.spinner("Parsing your file..."):
            html_content = uploaded_file.getvalue().decode("utf-8")
            title, tracks = extract_tracks_from_html_content(html_content)
            if tracks:
                st.session_state['tracks'] = tracks
                st.session_state['playlist_title'] = title
            else:
                st.error("No tracks found.")
    else:
        st.warning("Please upload a file.")

if 'tracks' in st.session_state:
    st.write(f"### {st.session_state['playlist_title']}")
    st.write(f"Found {len(st.session_state['tracks'])} tracks.")
    
    selected_tracks = st.multiselect(
        "Select tracks to download",
        options=st.session_state['tracks'],
        default=st.session_state['tracks'],
        format_func=lambda x: f"{x['Track Name']} - {x['Artists']}"
    )

    col1, col2, col3 = st.columns(3)
    with col1:
        if st.button("Download Selected"):
            if not selected_tracks: st.error("Please select tracks.")
            else: run_bulk_download(selected_tracks, st.session_state['playlist_title'])
    with col2:
        if st.button("Download ALL"):
            run_bulk_download(st.session_state['tracks'], st.session_state['playlist_title'])
    with col3:
        csv_text = "Track Name,Artists,Album\n"
        for t in st.session_state['tracks']:
            csv_text += f"\"{t['Track Name']}\",\"{t['Artists']}\",\"{t['Album']}\"\n"
        st.download_button(label="📄 Export CSV", data=csv_text, file_name=f"{st.session_state['playlist_title']}.csv", mime="text/csv")

st.divider()
st.info("💡 **Tip:** Use 'Add to Home Screen' on mobile!")
