// GENERATED from app/schemas.py by scripts/generate_media_preview_ts.py.
// Do not edit by hand; run python -m scripts.generate_media_preview_ts.

export interface PreviewMetadataOut {
  thumbnail: string | null;
  duration: number | null;
  timestamp: number | null;
  release_timestamp: number | null;
  upload_date: string | null;
  live_status: string | null;
  is_live: boolean | null;
}

export interface PreviewEntryOut {
  thumbnail: string | null;
  duration: number | null;
  timestamp: number | null;
  release_timestamp: number | null;
  upload_date: string | null;
  live_status: string | null;
  is_live: boolean | null;
  index: number;
  id: string;
  title: string;
  selection_id?: string | null;
  chapter_source?: string | null;
  chapter_page_count?: number | null;
  size_bytes?: number | null;
  size_estimate_bytes?: number | null;
}

export interface PreviewFormatOut {
  format_id: string;
  ext: string;
  resolution: string;
  vcodec: string;
  acodec: string;
  filesize: number | null;
}

export interface MediaPreviewOut {
  thumbnail: string | null;
  duration: number | null;
  timestamp: number | null;
  release_timestamp: number | null;
  upload_date: string | null;
  live_status: string | null;
  is_live: boolean | null;
  title: string;
  id: string;
  extractor: string;
  kind: 'playlist' | 'video' | 'original' | 'chapters';
  entry_count: number | null;
  entries: PreviewEntryOut[];
  formats: PreviewFormatOut[];
  subtitle_languages: string[];
  offset: number;
  max_entries: number;
  ordering: 'source';
  has_more: boolean;
  next_offset: number | null;
  recording_engine?: 'streamlink' | null;
  bbdown_engine?: 'bbdown' | null;
  playlist_media_kind?: 'audio' | null;
  original_item_count?: number | null;
  size_bytes?: number | null;
  size_estimate_bytes?: number | null;
}

export interface TorrentManifestFileOut {
  index: number;
  path: string;
  name: string;
  size_bytes: number;
}

export interface TorrentManifestOut {
  file_count: number;
  files: TorrentManifestFileOut[];
  torrent_metadata_sha256?: string | null;
}
