import requests
import gzip
import json
import os
import logging
import uuid
import time
import shutil
import random
import re
import xml.etree.ElementTree as ET
import urllib3
from io import BytesIO
from datetime import datetime, timezone
from urllib.parse import unquote, urlparse, urlunparse
from bs4 import BeautifulSoup

# Disable the InsecureRequestWarning
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# --- Configuration ---
OUTPUT_DIR = "playlists"
USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36'
REQUEST_TIMEOUT = 30 

REGION_MAP = {
    'us': 'United States', 'gb': 'United Kingdom', 'ca': 'Canada',
    'de': 'Germany', 'at': 'Austria', 'ch': 'Switzerland',
    'es': 'Spain', 'fr': 'France', 'it': 'Italy', 'br': 'Brazil',
    'mx': 'Mexico', 'ar': 'Argentina', 'cl': 'Chile', 'co': 'Colombia',
    'pe': 'Peru', 'se': 'Sweden', 'no': 'Norway', 'dk': 'Denmark',
    'in': 'India', 'jp': 'Japan', 'kr': 'South Korea', 'au': 'Australia'
}

TOP_REGIONS = ['United States', 'Canada', 'United Kingdom']

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# --- Helper Functions ---

def ensure_output_dir():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

def snapshot_files(prefixes):
    """Return the set of existing filenames in OUTPUT_DIR matching any prefix."""
    existing = set()
    for fname in os.listdir(OUTPUT_DIR):
        if any(fname.startswith(p) for p in prefixes):
            existing.add(fname)
    return existing

def remove_files(filenames):
    for fname in filenames:
        path = os.path.join(OUTPUT_DIR, fname)
        try:
            if os.path.isfile(path) or os.path.islink(path):
                os.unlink(path)
        except Exception as e:
            logger.error(f"Failed to delete {path}: {e}")

def fetch_url(url, is_json=True, is_gzipped=False, headers=None, stream=False, retries=3):
    headers = headers or {'User-Agent': USER_AGENT}
    for i in range(retries):
        try:
            response = requests.get(url, headers=headers, timeout=REQUEST_TIMEOUT, stream=stream)
            if response.status_code == 429:
                time.sleep((i + 1) * 10 + random.uniform(0, 5))
                continue
            response.raise_for_status()
            content = response.content
            if is_gzipped:
                try:
                    with gzip.GzipFile(fileobj=BytesIO(content), mode='rb') as f:
                        content = f.read()
                    content = content.decode('utf-8')
                except:
                    content = content.decode('utf-8')
            else:
                content = content.decode('utf-8')
            return json.loads(content) if is_json else content
        except Exception as e:
            logger.warning(f"Fetch failed (attempt {i+1}): {e}")
            if i < retries - 1: time.sleep(5)
    return None

def write_m3u_file(filename, content):
    filepath = os.path.join(OUTPUT_DIR, filename)
    with open(filepath, 'w', encoding='utf-8') as f:
        f.write(content)

def format_extinf(channel_id, tvg_id, tvg_chno, tvg_name, tvg_logo, group_title, display_name):
    chno_str = str(tvg_chno) if tvg_chno and str(tvg_chno).isdigit() else ""
    return (f'#EXTINF:-1 channel-id="{channel_id}" tvg-id="{tvg_id}" tvg-chno="{chno_str}" '
            f'tvg-name="{tvg_name.replace(chr(34), chr(39))}" tvg-logo="{tvg_logo}" '
            f'group-title="{group_title.replace(chr(34), chr(39))}",{display_name.replace(",", "")}\n')

# --- Standard Services ---

def get_anonymous_token(region: str = 'us') -> str | None:
    headers = {
        'Accept': 'application/json',
        'User-Agent': USER_AGENT,
        'X-Plex-Product': 'Plex Web',
        'X-Plex-Version': '4.150.0',
        'X-Plex-Client-Identifier': str(uuid.uuid4()).replace('-', ''),
        'X-Plex-Platform': 'Web',
    }
    x_forward_ips = {'us': '76.81.9.69'}
    if region in x_forward_ips: headers['X-Forwarded-For'] = x_forward_ips[region]
    params = {'X-Plex-Product': 'Plex Web', 'X-Plex-Client-Identifier': headers['X-Plex-Client-Identifier']}
    try:
        resp = requests.post('https://clients.plex.tv/api/v2/users/anonymous', headers=headers, params=params, timeout=15)
        resp.raise_for_status()
        return resp.json().get('authToken')
    except: return None

def generate_pluto_m3u():
    data = fetch_url('https://github.com/matthuisman/i.mjh.nz/raw/refs/heads/master/PlutoTV/.channels.json.gz', is_json=True, is_gzipped=True)
    if not data or 'regions' not in data: return

    for region in list(data['regions'].keys()) + ['all']:
        is_all = region == 'all'
        output_lines = [f'#EXTM3U url-tvg="https://github.com/matthuisman/i.mjh.nz/raw/master/PlutoTV/{region}.xml.gz"\n']
        channels = {}

        if is_all:
            for r_code, r_data in data['regions'].items():
                country_name = REGION_MAP.get(r_code.lower(), r_code.upper())
                for c_id, c_info in r_data.get('channels', {}).items():
                    channels[f"{c_id}-{r_code}"] = {
                        **c_info,
                        'original_id': c_id,
                        'country_group': country_name,
                        'service_group': c_info.get('group', 'Other')
                    }
        else:
            region_data = data['regions'].get(region, {}).get('channels', {})
            country_name = REGION_MAP.get(region.lower(), region.upper())
            for c_id, c_info in region_data.items():
                channels[c_id] = {
                    **c_info,
                    'original_id': c_id,
                    'country_group': country_name,
                    'service_group': c_info.get('group', 'Other')
                }

        sorted_channels = sorted(
            channels.items(),
            key=lambda x: (0 if x[1]['country_group'] in TOP_REGIONS else 1, x[1].get('name', ''))
        )

        for c_id, ch in sorted_channels:
            group_title = ch['country_group'] if is_all else ch['service_group']

            output_lines.extend([
                format_extinf(
                    c_id,
                    ch['original_id'],
                    ch.get('chno'),
                    ch['name'],
                    ch['logo'],
                    group_title,
                    ch['name']
                ),
                f"https://jmp2.uk/plu-{ch['original_id']}.m3u8\n"
            ])

        write_m3u_file(f"plutotv_{region}.m3u", "".join(output_lines))

def generate_plex_m3u():
    data = fetch_url('https://github.com/matthuisman/i.mjh.nz/raw/refs/heads/master/Plex/.channels.json.gz', is_json=True, is_gzipped=True)
    if not data or 'channels' not in data: return
    found_regions = set()
    for ch in data['channels'].values(): found_regions.update(ch.get('regions', []))
    for region in list(found_regions) + ['all']:
        token = get_anonymous_token(region if region != 'all' else 'us')
        if not token: continue
        output_lines = [f'#EXTM3U url-tvg="https://github.com/matthuisman/i.mjh.nz/raw/master/Plex/{region}.xml.gz"\n']
        channel_list = []
        for c_id, ch in data['channels'].items():
            if region == 'all' or region in ch.get('regions', []):
                group = REGION_MAP.get(region.lower(), region.upper()) if region != 'all' else REGION_MAP.get(ch.get('regions', [''])[0].lower(), ch.get('regions', ['Other'])[0].upper())
                channel_list.append((group, ch['name'].lower(), format_extinf(c_id, c_id, ch.get('chno'), ch['name'], ch.get('logo', ''), group, ch['name']), f"https://epg.provider.plex.tv/library/parts/{c_id}/?X-Plex-Token={token}\n"))
        if channel_list:
            channel_list.sort(key=lambda x: (0 if x[0] in TOP_REGIONS else 1, x[1]))
            for _, _, extinf, url in channel_list: output_lines.extend([extinf, url])
            write_m3u_file(f"plex_{region}.m3u", "".join(output_lines))

def generate_samsungtvplus_m3u():
    data = fetch_url('https://github.com/matthuisman/i.mjh.nz/raw/refs/heads/master/SamsungTVPlus/.channels.json.gz', is_json=True, is_gzipped=True)
    if not data or 'regions' not in data: return
    slug_template = data.get('slug', '{id}.m3u8')

    for region in list(data['regions'].keys()) + ['all']:
        is_all = region == 'all'
        output_lines = [f'#EXTM3U url-tvg="https://github.com/matthuisman/i.mjh.nz/raw/master/SamsungTVPlus/{region}.xml.gz"\n']
        channels = {}

        if is_all:
            for r_code, r_info in data['regions'].items():
                country_name = REGION_MAP.get(r_code.lower(), r_code.upper())
                for c_id, c_info in r_info.get('channels', {}).items():
                    channels[f"{c_id}-{r_code}"] = {
                        **c_info,
                        'original_id': c_id,
                        'country_group': country_name,
                        'service_group': c_info.get('group', 'Other')
                    }
        else:
            region_data = data['regions'].get(region, {}).get('channels', {})
            country_name = REGION_MAP.get(region.lower(), region.upper())
            for c_id, c_info in region_data.items():
                channels[c_id] = {
                    **c_info,
                    'original_id': c_id,
                    'country_group': country_name,
                    'service_group': c_info.get('group', 'Other')
                }

        sorted_channels = sorted(
            channels.items(),
            key=lambda x: (0 if x[1]['country_group'] in TOP_REGIONS else 1, x[1].get('name', '').lower())
        )

        for c_id, ch in sorted_channels:
            group_title = ch['country_group'] if is_all else ch['service_group']

            output_lines.extend([
                format_extinf(
                    c_id,
                    ch['original_id'],
                    ch.get('chno'),
                    ch['name'],
                    ch['logo'],
                    group_title,
                    ch['name']
                ),
                f"https://jmp2.uk/{slug_template.replace('{id}', ch['original_id'])}\n"
            ])

        write_m3u_file(f"samsungtvplus_{region}.m3u", "".join(output_lines))

def generate_roku_m3u():
    data = fetch_url('https://i.mjh.nz/Roku/.channels.json', is_json=True)
    if not data: return

    # Map granular Roku genre tags to consolidated group names
    ROKU_GROUP_MAP = {
        # News & Weather
        'News': 'News', 'Newsmagazine': 'News', 'Special': 'News', 'Politics': 'News',
        'Weather': 'Weather',

        # Sports (general)
        'Sports': 'Sports', 'Sports Talk': 'Sports', 'Olympics': 'Sports',
        'Action Sports': 'Sports', 'Action': 'Sports',

        # Sports (specific — fold into Sports)
        'Baseball': 'Sports', 'Basketball': 'Sports', 'Football': 'Sports',
        'Soccer': 'Sports', 'Hockey': 'Sports', 'Tennis': 'Sports', 'Golf': 'Sports',
        'Boxing': 'Sports', 'Mixed Martial Arts': 'Sports', 'Martial Arts': 'Sports',
        'Wrestling': 'Sports', 'Rugby': 'Sports', 'Volleyball': 'Sports',
        'Skateboarding': 'Sports', 'Snowboarding': 'Sports', 'Surfing': 'Sports',
        'Cycling': 'Sports', 'Bicycle': 'Sports', 'Bmx Racing': 'Sports',
        'Bullfighting': 'Sports', 'Rodeo': 'Sports', 'Western': 'Sports',
        'Fishing': 'Sports', 'Hunting': 'Sports', 'Outdoors': 'Sports',
        'Boat Racing': 'Sports', 'Drag Racing': 'Sports', 'Motorsports': 'Sports',
        'Motorcycle': 'Sports', 'Motorcycle Racing': 'Sports',
        'Judo': 'Sports', 'Karate': 'Sports', 'Billiards': 'Sports',

        # Auto
        'Auto': 'Auto & Motorsports', 'Auto Racing': 'Auto & Motorsports',

        # Movies
        'Adventure': 'Movies', 'Thriller': 'Movies', 'Suspense': 'Movies',
        'Science Fiction': 'Movies', 'Fantasy': 'Movies', 'Horror': 'Movies',

        # TV / Entertainment
        'Entertainment': 'TV & Entertainment', 'Sitcom': 'TV & Entertainment',
        'Drama': 'TV & Entertainment', 'Soap': 'TV & Entertainment',
        'Talk': 'TV & Entertainment', 'Reality': 'TV & Entertainment',
        'Comedy Drama': 'TV & Entertainment', 'History': 'TV & Entertainment',

        # Comedy
        'Comedy': 'Comedy', 'Romantic Comedy': 'Comedy',

        # Romance
        'Romance': 'Romance',

        # Documentary
        'Documentary': 'Documentary', 'Nature': 'Documentary',

        # Music
        'Music': 'Music',

        # Anime
        'Anime': 'Anime',

        # Gaming & Tech
        'Gaming': 'Gaming & Tech', 'Computers': 'Gaming & Tech',
        'Esports': 'Gaming & Tech',

        # Faith
        'Faith': 'Faith & Family', 'Religious': 'Faith & Family',
        'Family': 'Faith & Family',

        # Health
        'Health': 'Health', 'Medical': 'Health',
    }

    channels = data.get('channels', {})

    group_map = {}
    for c_id, ch in channels.items():
        raw_group = ch['groups'][0] if ch.get('groups') else 'Other'
        group = ROKU_GROUP_MAP.get(raw_group, raw_group)
        group_map.setdefault(group, []).append((c_id, ch))

    output_lines = ['#EXTM3U url-tvg="https://github.com/matthuisman/i.mjh.nz/raw/master/Roku/all.xml.gz"\n']
    for group in sorted(group_map.keys()):
        for c_id, ch in sorted(group_map[group], key=lambda x: x[1].get('name', '').lower()):
            output_lines.extend([
                format_extinf(c_id, c_id, ch.get('chno'), ch['name'], ch['logo'], group, ch['name']),
                f"https://jmp2.uk/rok-{c_id}.m3u8\n"
            ])

    write_m3u_file("roku_all.m3u", "".join(output_lines))

# Prefixes each generator owns. Used to replace only that generator's files
# on success, and to leave them alone on failure.
GENERATOR_PREFIXES = {
    "pluto":         ("plutotv_",),
    "plex":          ("plex_",),
    "samsungtvplus": ("samsungtvplus_",),
    "roku":          ("roku_",),
}

if __name__ == "__main__":
    ensure_output_dir()

    generators = [
        ("pluto",         generate_pluto_m3u),
        ("plex",          generate_plex_m3u),
        ("samsungtvplus", generate_samsungtvplus_m3u),
        ("roku",          generate_roku_m3u),
    ]

    for name, func in generators:
        prefixes = GENERATOR_PREFIXES[name]
        before = snapshot_files(prefixes)
        try:
            func()
            after = snapshot_files(prefixes)
            # Delete only this generator's own stale files it did NOT rewrite
            # this run (e.g. a region dropped upstream). Never touches others.
            stale = (before - after)
            remove_files(stale)
            if stale:
                logger.info(f"[OK] {name} (pruned {len(stale)} stale file(s))")
            else:
                logger.info(f"[OK] {name}")
        except Exception as e:
            msg = f"{name} generator failed and was skipped: {e}"
            logger.warning(f"[BROKEN] {msg}")
            print(f"::warning title=Generator failed::{msg}")
            # Deliberately do nothing to files: leave last-good output intact.
