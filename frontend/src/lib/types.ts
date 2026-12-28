// Types mirroring kara_align/models.py and the view payloads in docs/api.md.
// Times are integer ms on the original audio timeline, intervals [start, end).

export type Mode = 'plain' | 'lrc' | 'separate';
export type Role = 'original' | 'vocals' | 'instrumental';
export type Source = Role | 'mix';

export type RubyScript = 'mixed' | 'hiragana' | 'katakana' | 'romaji';
export type SegmentRubyScript = 'as_written' | 'hiragana' | 'katakana' | 'romaji';
export type RubyTargetKind = 'kanji' | 'digit' | 'latin' | 'kana';
export type AlignMode = 'auto' | 'kana' | 'latin';

export interface Unit { id: string; reading: string; surface: string; ruby?: string; flags: string[] }

export interface Segment {
  id: string;
  surface: string;
  reading: string | null;
  lang: 'ja' | 'zh' | 'yue' | 'en' | 'other';
  units: Unit[];
  reading_source: 'rule' | 'manual' | 'ai' | 'asr' | 'import' | 'none';
  confirmed: boolean;
  uncertain: boolean;
  candidates: string[];
  note: string;
  /** the ruby is shown in katakana, as the lyrics book writes this reading (宿敵 → ライバル) */
  katakana?: boolean;
  /** per-word ruby script override (null/undefined = follow style) */
  ruby_script?: SegmentRubyScript | null;
  /** custom display ruby text overriding units (Option B; null/'' = normal units) */
  ruby_text?: string | null;
  /** alignment mode for Western words with kana readings */
  align_mode?: AlignMode;
  /** brackets holding the reading of the word before them (宿敵(ライバル)): not shown, not sung */
  hidden?: boolean;
  /** this word's ruby: null as the style says (仅汉字 / 全部), true always, false never */
  show_ruby?: boolean | null;
}

export interface LineAnchor { abs_ms: number; hard: boolean; tolerance_ms: number; note: string }

/** Kinds that are sung (aligned) and drawn as lyrics; a 和声 line can get a row of its own. */
export function isSung(l: Pick<Line, 'kind' | 'sing'>): boolean {
  return l.sing && (l.kind === 'lyric' || l.kind === 'harmony');
}

export interface Line {
  id: string;
  text: string;
  kind: 'lyric' | 'harmony' | 'translation' | 'romanization' | 'meta' | 'blank';
  sing: boolean;
  segments: Segment[];
  imported_start_ms: number | null;
  imported_end_ms: number | null;
  anchor: LineAnchor | null;
  translation: string | null;
  romanization: string | null;
  voice: string;
  confirmed: boolean;
  source: { origin: string; raw_index: number | null; merged_from: string[]; split_from: string | null; tag_index: number };
  /** who sings it (numbers of the style's singers, 1-based; several = together); empty: the style's own colours */
  singers?: number[];
  /** parts sung by others than `singers`: character ranges [start, end) of `text` */
  singer_spans?: SingerSpan[];
  /** countdown dots before this line: null = as the style's rules say, true / false = always / never */
  countdown?: boolean | null;
  /** 不参与分离: the original sound over this line is kept in the instrumental (its vocal is not removed) */
  keep_vocal?: boolean;
}

export interface SingerSpan { start: number; end: number; singers: number[] }

/** One singer of a karaoke style: "" colours are derived from `color` */
export interface KaraokeSinger {
  name: string;
  /** a short name beside the lines / in the legend ('' = the name) */
  label?: string;
  /** an uploaded picture (GET /api/karaoke/pictures/{id}) beside the lines and in the legend; '' = none */
  picture?: string;
  /** the key that assigns this singer on the 演唱者 page ('' = none; one of SINGER_KEYS) */
  key: string;
  color: string; color_unsung: string; color_sung: string; outline_color: string; glow_unsung: string; glow_sung: string;
}
/** Singers for songs with several voices; parts sung together: split into bands or blended, top-to-bottom or side by side */
export type SingerMix = 'split' | 'gradient';
export type SingerDirection = 'vertical' | 'horizontal';
/** Singers who sing together: a key (e.g. 3 = 1+2; no singer and no other combination has it) and
 *  their own look (null: the singers' setting) */
export interface SingerCombo {
  key: string; singers: number[]; mix?: SingerMix | null; direction?: SingerDirection | null;
  /** its own name beside its lines and in the legend (e.g. 全员); '' = the singers' names */
  label?: string;
}
export interface KaraokeSingers {
  /** the look of parts sung together, unless a combination of the same singers has its own;
   *  vertical: top to bottom; horizontal: left to right across each run sung together */
  members: KaraokeSinger[]; mix: SingerMix; direction: SingerDirection;
  /** the reading over a part sung together: split like the lyric, the first singer's colours, or
   *  'auto' (the first singer's when split top to bottom) */
  ruby?: 'auto' | 'split' | 'first';
  combos?: SingerCombo[];
  /** after the title card: who each colour is (分色列表), for legend_ms */
  legend?: boolean; legend_ms?: number;
  /** who sings each line, written at its start or end */
  labels?: 'off' | 'start' | 'end';
  /** a singer with a picture is labelled by it, its name, or both */
  label_content?: 'picture' | 'text' | 'both';
}
/** A saved set of singers (演唱者预设): names, colours, keys, combinations, how parts sung together look */
export interface SingerPreset { id: string; name: string; updated: string | null; singers: KaraokeSingers }
/** POST /api/karaoke/singer-colors: a singer's colours with the derived ones filled in */
export interface SingerColors { sung: string; unsung: string; outline: string; glow_sung: string; glow_unsung: string; translation: string; sparkle: string }

export interface LyricsDoc {
  language: string;
  meta: { title: string | null; artist: string | null; album: string | null; duration_ms: number | null };
  lines: Line[];
  embedded_offset_raw: string | null;
  embedded_shift_ms: number;
  embedded_offset_note: string;
}

export interface CalibrationCheck { line_id: string; marked_ms: number; residual_ms: number }
export interface Calibration {
  user_shift_ms: number;
  confirmed: boolean;
  reference_line_id: string | null;
  marked_ms: number | null;
  checks: CalibrationCheck[];
  history: unknown[];
}

export interface AudioAsset {
  id: string;
  role: Role | 'mix';
  sha256: string;
  path: string | null;
  duration_ms: number;
  sample_rate: number;
  channels: number;
  num_samples: number;
  origin_offset_samples: number;
  sync_checked: boolean;
  sync_report: Record<string, any> | null;
  /** stems of earlier separations / imports are kept but inactive: only the active one plays and exports */
  active: boolean;
  source: { kind: string; filename: string | null; model: string | null; model_version: string | null; notes: string[]; config: Record<string, any>; parent_sha256: string | null };
}

export interface DecodeConfig {
  left_margin_ms: number; right_margin_ms: number; soft_sigma_ms: number; soft_lambda: number;
  huber_delta: number; hard_tolerance_ms: number; joint_context_lines: number; tight_gap_ms: number;
  band_frames: number | null;
}
export interface AlignConfig {
  backend_auto?: boolean;
  backend: string;
  model_id: string | null;
  model_revision: string | null;
  device: string;
  audio_role: 'original' | 'vocals';
  chunk_s: number;
  context_s: number;
  decode: DecodeConfig;
  checks: Record<string, number>;
  retry: { enabled: boolean; max_candidates_per_line: number; max_total_candidates: number };
  tail: { strategy: 'off' | 'trim' | 'energy'; max_extend_ms: number; max_trim_ms: number; energy_floor_db: number };
}

export interface ManualEdit { start_ms: number | null; end_ms: number | null; locked: boolean; at: string; note: string }

export interface UnitTiming {
  unit_id: string;
  line_id: string;
  segment_id: string;
  reading: string;
  start_ms: number | null;
  end_ms: number | null;
  status: 'ok' | 'failed' | 'unaligned' | 'skipped';
  reason: string | null;
  model_start_ms: number | null;
  model_end_ms: number | null;
  tail: { original_end_ms: number | null; new_end_ms: number | null; method: string; reason: string } | null;
  manual: ManualEdit | null;
  manual_history: ManualEdit[];
  acoustic_score: number | null;
  flags: string[];
}

export interface Issue {
  code: string;
  severity: 'info' | 'warning' | 'error';
  line_id: string | null;
  unit_id: string | null;
  message: string;
  data: Record<string, any>;
}

export interface LineTiming {
  line_id: string;
  start_ms: number | null;
  end_ms: number | null;
  status: string;
  reason: string | null;
  anchor_ms: number | null;
  anchor_kind: 'soft' | 'hard' | null;
  anchor_residual_ms: number | null;
  window_ms: [number, number] | null;
  context_line_ids: string[];
  audio_role: string | null;
  candidate: string | null;
  flags: string[];
}

export interface Candidate { id: string; line_id: string; label: string; units: UnitTiming[]; summary: Record<string, any> }

export interface AlignmentResult {
  id: string;
  created: string;
  mode: Mode;
  backend: { name: string; model_id: string; model_revision: string | null; license: string | null; profile: string; sample_rate: number };
  config: AlignConfig;
  snapshot: { mode: Mode; audio_role: string; line_ids: string[]; audio_asset_id: string };
  coverage: { full: boolean; line_ids: string[]; from_ms: number | null; to_ms: number | null };
  lines: LineTiming[];
  units: UnitTiming[];
  issues: Issue[];
  candidates: Candidate[];
  stale: boolean;
  stale_reason: string | null;
  parent_result_id: string | null;
  stats: Record<string, any>;
}

export interface MixSettings { vocal_keep_pct: number; instrumental_pct: number; master: number; limiter: 'none' | 'normalize_peak' }

export interface AiRoundtrip { id: string; created: string; snapshot_id: string; line_ids: string[]; status: string; applied_at: string | null }

export interface BackgroundAsset {
  id: string; sha256: string; path: string; filename: string | null; kind: 'image' | 'video';
  width: number; height: number; duration_ms: number | null;
  /** a cover-as-background (see KaraokeStyle.background): 'blur' = whole frame, 'split' = a side panel */
  cover?: 'blur' | 'split' | null;
  /** which side the cover panel sits on when cover === 'split' */
  side?: 'left' | 'right' | null;
}

/** What a burned video shows by default (ProjectView.view.picture). */
export interface PictureInfo {
  source: 'background' | 'video' | 'black'; width: number; height: number; kind?: 'image' | 'video'; filename?: string | null;
}

export interface VideoAsset {
  id: string;
  sha256: string;
  path: string | null;
  filename: string | null;
  container: string;
  duration_ms: number;
  width: number | null;
  height: number | null;
  fps: number | null;
  video_codec: string | null;
  audio_codec: string | null;
  audio_offset_s: number;
  audio_sha256: string;
}

export interface KaraokeStyle {
  version: number;
  /** name of the saved style it was loaded from ("" = none) */
  preset: string;
  layout: {
    position: 'bottom' | 'top' | 'center'; lines: number; arrangement: 'alternate' | 'center';
    margin_v: number; line_spacing: number; margin_h: number; alternate_indent: number; shrink_long_lines: boolean;
    /** long lines: split at a space / punctuation, or where the AI readings suggested; off = keep whole */
    wrap?: 'off' | 'auto' | 'ai';
    /** a line still too wide may reach this close to the frame's edges before it shrinks */
    edge_margin?: number;
    /** position === 'center': the column flows (flow) or the sung line is pinned on a reading line (prompter) */
    center_scroll?: 'flow' | 'prompter';
    /** position === 'center': where the reading line sits, as a share of the frame's height (0.2–0.8) */
    reading_line?: number;
    /** prompter: the neighbouring lines stay visible and the column steps up a line at a time */
    prompter_neighbors?: boolean;
    /** centre mode: how far (%) the lines that are not being sung step back */
    inactive_dim?: number;
    /** centre mode: the column fades out toward the top and bottom edges instead of cutting off */
    edge_fade?: boolean;
    /** centre mode: the line being sung is drawn larger by this much (% of its normal size, 100 = off) */
    current_scale?: number;

    /** 和声 lines get their own centred row outside the lyric block, so the next lyric still shows early */
    harmony_center?: boolean;
  };
  text: {
    font: string; size: number; bold: boolean; color_unsung: string; color_sung: string; outline_color: string;
    /** the outline once sung; '' = the same as outline_color */
    outline_color_sung?: string;
    outline: number; shadow: number; shadow_color: string; shadow_opacity: number;
  };
  ruby: {
    enabled: boolean; script: RubyScript; target: 'kanji' | 'all'; targets?: RubyTargetKind[] | null; size_pct: number; gap: number;
    fit: 'widen' | 'overflow'; sweep: 'own' | 'base'; follow_colors: boolean; font: string; color_unsung: string; color_sung: string;
    outline_color: string; outline: number;
    /** the outline once sung ('' = the same); shown when the ruby sweeps with the lyric */
    outline_color_sung?: string;
  };
  translation: {
    enabled: boolean; position: 'opposite' | 'block' | 'line'; size_pct: number; font: string; bold: boolean;
    color: string; outline_color: string; outline: number; shadow: number; glow: boolean;
    /** with singers: the glow in the line's singers' colours (several: blended left to right); the text keeps its colour */
    singer_glow?: boolean;
  };
  glow: { enabled: boolean; color_unsung: string; color_sung: string; size: number; blur: number; strength: number; ruby: boolean };
  timing: {
    lead_in_ms: number; hold_ms: number; highlight: 'sweep' | 'instant'; early_show: boolean;
    advance_ms: number; fade_in_ms: number; fade_out_ms: number;
  };
  /** effects around the lyrics, fired by each syllable as it is sung */
  effects: { kind: EffectKind; amount: number; size: number; color: string; ruby: boolean; behind: boolean };
  /** the colour template the colours came from; null once a colour or effect is changed by hand */
  theme?: { template: 'plain' | 'glow'; color: string; secondary: string } | null;
  /** song title card in a top corner at the start */
  info: {
    enabled: boolean; position: 'top-left' | 'top-right'; fields: SongInfoField[];
    start_ms: number; duration_ms: number; size: number; margin: number; color: string; accent: string;
    /** the same card again at the end of the song (on whenever the card is) */
    outro?: boolean; outro_duration_ms?: number;
    /** where the card sits: auto follows the layout, or a top corner, the scrolling column, under the cover */
    placement?: 'auto' | 'corner' | 'column' | 'cover';
    /** the two cards only, from the start to the end of the song, or again in the long gaps with no lyric */
    mode?: 'start' | 'persist' | 'repeat';
    /** mode 'repeat': a stretch this long (ms) with no lyric on screen shows the card again */
    repeat_gap_ms?: number;
    /** the lines under the title, opacity in % (100 = fully opaque) */
    sub_opacity?: number;
    /** a dark plate behind the card, so it reads on a busy picture */
    plate?: boolean;
  };
  /** no video / photo: draw the song's cover as the picture (see POST …/background/cover) */
  background?: { mode: 'none' | 'blur' | 'split'; blur: number; dim: number; side: 'left' | 'right' };
  /** burn-in audio: vocals kept at this % over the full instrumental */
  output?: { vocal_keep_pct: number };
  /** singers (多人演唱): who sings which part is kept in the lyrics (Line.singers / singer_spans) */
  singers?: KaraokeSingers;
  /** countdown dots before the first line / after a long pause (time based; a line can say otherwise) */
  countdown?: KaraokeCountdown;
  /** a thin line along one edge showing how far into the audio the video is (for a frame with no background) */
  progress?: KaraokeProgress;
  /** text or symbols (colour emoji in their own colours) and a picture at the start / end of every line;
   *  '' colour = the lyrics' unsung colour */
  decor?: { start: string; end: string; color: string; size_pct: number; start_picture?: string; end_picture?: string };
  /** pitch curve / note-name overlay (preview + burned videos) */
  pitch?: KaraokePitch;
}

export interface KaraokePitch {
  enabled: boolean;
  position: 'top' | 'bottom';
  height_pct: number;
  curve_color: string;
  curve_width: number;
  note_color: string;
  note_size_pct: number;
  show_grid: boolean;
  show_hz: boolean;
  opacity: number;
}

export const PITCH_DEFAULTS: KaraokePitch = {
  enabled: false, position: 'top', height_pct: 100, curve_color: '#70FFD8', curve_width: 3,
  note_color: '#80D8FF', note_size_pct: 100, show_grid: true, show_hz: true, opacity: 62,
};

export interface KaraokeCountdown { intro: boolean; interlude: boolean; min_gap_ms: number; dots: number }

/** A thin line showing how far into the audio the video is; '' colour = the lyrics' sung colour */
export interface KaraokeProgress {
  enabled: boolean; position: 'top' | 'bottom'; thickness: number; color: string; opacity: number;
}

/** A saved subtitle style (预设); 默认 is built in and read-only. */
export interface SavedStyle { id: string; name: string; builtin: boolean; updated: string | null; style: KaraokeStyle }

export type SongInfoField = 'title' | 'artist' | 'album' | 'lyricist' | 'composer' | 'arranger';
/** GET /api/projects/{id}/karaoke/info: what the song data fills, and the project's own text (null = automatic) */
export interface SongInfo { fields: Partial<Record<SongInfoField, string>>; labels: Record<SongInfoField, string>; text: string | null }

export type EffectKind = 'none' | 'pulse' | 'ring' | 'shine' | 'sparkle' | 'petals' | 'hearts' | 'ball';

export interface FontFamily { family: string; names: string[]; bold: boolean }

export interface Project {
  id: string;
  name: string;
  created: string;
  updated: string;
  mode: Mode;
  lyrics: LyricsDoc;
  sources: { id: string; origin: string; kind: string; filename: string | null; url: string | null; platform_song_id?: string | null; created: string }[];
  calibration: Calibration;
  ai_roundtrips: AiRoundtrip[];
  config: AlignConfig;
  audio: AudioAsset[];
  results: AlignmentResult[];
  active_result_id: string | null;
  mix: MixSettings;
  video?: VideoAsset | null;
  /** a picture, or a video played in a loop, shown behind the subtitles instead of the video / black */
  background?: BackgroundAsset | null;
  karaoke?: KaraokeStyle;
  song_info_text?: string | null;
}

export interface ResultSummary {
  id: string;
  created: string;
  mode: Mode;
  stale: boolean;
  stale_reason: string | null;
  coverage: AlignmentResult['coverage'];
  parent_result_id: string | null;
  n_units: number;
  n_failed: number;
  n_issues: number;
  n_manual: number;
  audio_role: string;
  backend: string;
}

export interface ProjectView {
  project: Project;
  view: {
    effective_starts: Record<string, { ms: number; kind: 'soft' | 'hard' }>;
    calibration_issues: Issue[];
    mode_notice: string | null;
    results: ResultSummary[];
    capability_warnings: string[];
    /** ``outdated``: a stem separated from a replaced original (not usable) */
    audio: Partial<Record<Role, { asset_id: string; available: boolean; outdated?: boolean; duration_ms: number; sample_rate: number; keep_vocal_hash?: string }>>;
    picture?: PictureInfo;
    /** the lyrics came from a music link: its cover can become the picture (POST …/background/cover) */
    cover?: boolean;
    /** lines starting with singer names ("A：…"), which the 演唱者 page can assign and take out */
    singer_markers?: number;
  };
  [extra: string]: any;
}

export interface ProjectListItem { id: string; name: string; mode: Mode; updated: string; /** bytes of the project's folder */ size?: number }

/** GET /api/storage: what MiliKara keeps on disk (bytes). */
export interface StorageProject extends ProjectListItem {
  size: number;
  parts: { media: number; stems: number; background: number; exports: number; unused: number; other: number };
  exports: { filename: string; size: number; modified: number }[];
  stems: boolean;
  /** a task or operation is working on it: nothing can be deleted meanwhile */
  busy: boolean;
}
export interface StorageInfo {
  root: string;
  disk: { total: number | null; free: number | null };
  projects: StorageProject[];
  projects_size: number;
  cache: { size: number; parts: Record<string, number> };
  models: { size: number; path: string | null };
  leftovers: { size: number; parts: Partial<Record<'asset' | 'upload' | 'folder' | 'deleted', number>> };
  /** something is running (the cache cannot be cleared) */
  working: boolean;
  freed?: number;
}

export interface Job {
  id: string;
  kind: string;
  project_id: string | null;
  status: 'queued' | 'running' | 'succeeded' | 'failed' | 'cancelled';
  progress: number;
  message: string;
  error: string | null;
  created: string;
  finished: string | null;
  output: any;
  meta?: Record<string, any> | null;
  label?: string;
}

export type AsrDownloadSource = 'auto' | 'hf-mirror' | 'huggingface' | 'custom';

export interface AsrPresetInfo {
  name: string;
  model_id: string;
  label: string;
  size_hint: string;
  license: string;
  output_script: 'mms_dict' | 'kana' | 'mixed' | 'ctc';
  engine?: string;
  requires_download: boolean;
  downloaded: boolean;
  local_path: string | null;
  models_dir?: string;
  manual_dir?: string;
  linked_path?: string | null;
  source_kind?: 'bundled' | 'local' | 'linked' | 'linked_missing' | 'hf_cache' | 'modelscope_cache' | null;
  notes: string;
}

export interface AsrLocalInspectResult {
  valid: boolean;
  preset: string;
  detected_preset: string | null;
  resolved_path: string | null;
  file_count: number;
  total_bytes: number;
  warnings: string[];
  error: string | null;
}

export interface AudioSegmentMeta {
  seg_index: number;
  surface: string;
  old_reading: string | null;
  new_reading: string;
  heard_reading: string;
  match_kind: 'mms_dict' | 'dict' | 'open_asr' | 'kept';
  confidence: 'high' | 'medium' | 'rejected';
  old_score: number | null;
  new_score: number | null;
  delta_score: number | null;
  katakana: boolean;
}

export interface AudioLineMeta {
  start_ms: number;
  end_ms: number;
  heard_kana: string;
  anchor_quality: number;
  confidence: 'high' | 'medium' | 'unchanged';
  segments: AudioSegmentMeta[];
}

export interface AudioReadingOutput {
  report_id: string;
  report: PatchReport;
  audio_meta: {
    audio_asset_id: string;
    audio_role: 'original' | 'vocals';
    preset: string;
    device: string;
    elapsed_s: number;
    warnings: string[];
    lines: Record<string, AudioLineMeta>;
  };
}

export interface Info {
  version: string;
  backends: { name: string; description: string; languages: string[]; available: boolean; default_model: string | null; license: string; missing?: string[] }[];
  separation_presets: { name: string; model_filename: string; architecture: string; notes: string; license_note: string }[];
  separation_available: boolean;
  asr_presets?: AsrPresetInfo[];
  export_formats: Record<string, { filename: string; description: string }>;
  /** another server process on the same workspace runs the task queue (this one only shows it) */
  tasks_elsewhere?: boolean;
}

/** GET /api/projects/{pid}/exports */
export interface ExportFile { filename: string; url: string; size: number; modified: string }

export interface LyricsPreview {
  preview_id: string | null;
  detected: string;
  warnings: string[];
  error: string | null;
  doc: LyricsDoc | null;
  extra_tracks: Record<string, string>;
  route?: 'json-project' | 'json-alignment' | 'json-reading-patch';
  song?: Record<string, any>;
}

export interface FetchedSong {
  platform: string;
  song_id: string;
  title: string | null;
  artists: string[];
  album: string | null;
  duration_ms: number | null;
  tracks: Record<string, string>;
  has_timestamps: Record<string, boolean>;
  notes?: string[];
}
export interface SongRef { platform: string; song_id: string; title: string; artists: string[]; album: string | null; duration_ms: number | null }
export type LinkResult =
  | { kind: 'song'; song: FetchedSong }
  | { kind: 'collection'; platform: string; title: string | null; songs: SongRef[] };

export interface PairItem { line_id: string; line_text: string; text: string; method: string; delta_ms?: number | null }
export interface TrackPreview { kind: string; pairs: PairItem[]; unmatched_line_ids: string[]; unmatched: string[] }

export interface PatchLine {
  line_id: string;
  status: string;
  reasons: string[];
  diff: {
    surface: string; old_reading: string | null; new_reading: string | null; old_units: string[]; new_units: string[];
    katakana?: boolean; hidden?: boolean;
  }[];
}
export interface PatchReport { ok: boolean; snapshot_match: boolean; warnings: string[]; errors: string[]; lines: PatchLine[]; missing_line_ids?: string[] }

export interface ExportInline { filename: string; media_type: string; content: string; warnings: string[] }

// ------------------------------------------------------------------ app settings / simple mode

/** 'manual': the prompt is copied into any web chat and the reply pasted back */
export type AiProviderId = 'manual' | 'claude' | 'codex' | 'openai';

export interface AppSettings {
  version: number;
  /** look for a newer version (the latest GitHub release) when the app is opened */
  check_updates?: boolean;
  /** burn videos with the graphics card's encoder where one works (falls back to the CPU) */
  hardware_encoding?: boolean;
  /** custom folder for exported files; '' = each project's own exports folder */
  export_dir?: string;
  ai: {
    /** AI readings on / off (tasks and the one-click button) */
    enabled: boolean;
    provider: AiProviderId; model: string; base_url: string; api_key_env: string; timeout_s: number;
    /** free-text language / dialect note appended to the readings prompt (e.g. 琉球语), honoured first */
    lang_hint: string;
    claude_cli?: CliChoice; codex_cli?: CliChoice;
    has_api_key: boolean; env_key_present: boolean;
  };
  simple: {
    default_mode: Mode; separate: boolean; separation_preset: string;
    separation_device: 'auto' | 'cpu';
    audio_readings?: boolean; asr_preset?: string; asr_device?: 'auto' | 'cpu';
    asr_download_source?: AsrDownloadSource; asr_custom_endpoint?: string; asr_local_paths?: Record<string, string>;
    karaoke: KaraokeStyle; auto_export: boolean;
    /** LRC offset of new tasks: mark the first line by hand, or detect it after separation */
    calibration: 'manual' | 'auto';
    /** the sound of the videos, one video each */
    video_audio: AudioVersion[]; vocal_keep_pct: number; quality: 'standard' | 'high';
    /** last choices of the new-task form (step 4) */
    task_style: TaskStyleOptions;
  };
}

/** A simple-mode task's subtitle choices (bound to the task when it is added). */
export interface TaskStyleOptions {
  source: 'template' | 'saved' | 'default';
  template: 'plain' | 'glow';
  color: string;
  /** second theme colour; '' = one colour */
  secondary: string;
  saved_id: string;
  /** null: as the chosen style says */
  translation: boolean | null;
  song_info: boolean | null;
  ruby: 'style' | 'mixed' | 'hiragana' | 'katakana' | 'romaji' | 'off';
  /** null: as the chosen style says */
  ruby_target?: 'kanji' | 'all' | null;
  ruby_targets?: RubyTargetKind[] | null;
  /** the effect as each syllable is sung; null: as the chosen style says */
  effects?: EffectKind | null;
  /** countdown dots before the first line / after a long pause; null: as the chosen style says */
  countdown_intro?: boolean | null;
  countdown_interlude?: boolean | null;
  /** one video each; null: the settings' choice */
  video_audio: AudioVersion[] | null;
  /** vocals kept with "mix"; null: the settings' level */
  vocal_keep_pct?: number | null;
}

/** POST /api/karaoke/theme */
export interface ThemePreview { palette: Record<string, string>; style: KaraokeStyle }

/** Partial update for PUT /api/settings (api_key / clear_api_key are write-only). */
export interface SettingsPatch {
  ai?: Partial<AppSettings['ai']> & { api_key?: string; clear_api_key?: boolean };
  simple?: Partial<AppSettings['simple']> & { reset_karaoke?: boolean };
  check_updates?: boolean;
  hardware_encoding?: boolean;
  export_dir?: string;
}

/** Where a CLI was found: on PATH, a desktop app's own copy, inside a WSL distribution, or a typed path */
export interface CliLocation { source: 'path' | 'app' | 'wsl' | 'custom'; program: string; distro: string; version: string; where: string; label: string }
export interface AiProviderInfo {
  id: Exclude<AiProviderId, 'none'>; label: string; available: boolean; version: string | null; detail: string;
  /** a CLI: every place it was found, the setting ("auto" / "path" / "app" / "wsl:<distro>" / "custom") and the one in use */
  locations?: CliLocation[]; where?: string; chosen?: CliLocation | null;
}
/** Which copy of Claude Code / Codex runs */
export interface CliChoice { where: string; path: string }

export type TaskStatus = 'preparing' | 'queued' | 'running' | 'waiting' | 'succeeded' | 'failed' | 'cancelled' | 'interrupted';

export interface PipelineStage { key: string; label: string; status: 'pending' | 'running' | 'waiting' | 'done' | 'skipped' | 'failed'; progress: number; message: string }

/** What the user confirms right after an LRC task is added (see pipeline.calibration_request). */
export interface CalibrationRequest {
  line_id: string; line_text: string; lrc_ms: number; lines: { id: string; text: string; lrc_ms: number }[];
  check_line: { id: string; text: string; lrc_ms: number } | null;
  asset_id: string | null; duration_ms: number | null; confirmed_ms?: number;
  /** the offset already set on the project (e.g. in the detailed mode's calibration page), as a marker */
  current_ms?: number | null;
  /** timed lines starting after the end of the audio (a shortened video): left out of the subtitles */
  lines_after_audio?: number; lines_total?: number;
  /** the automatic detection (tasks set to "auto"), when it was not sure enough to go on by itself */
  auto?: { shift_ms?: number; tight?: number; lines?: number; tight_lines?: number; drift_ms?: number; reason: string; confident?: boolean } | null;
}

export interface PipelineTask {
  id: string; created: string; finished: string | null; name: string; mode: Mode; media_filename: string;
  /** a picture / video shown behind the subtitles ('' = none) */
  background_filename?: string;
  /** 只分离人声模式：可选的独立分离音源（'' = 用视频内嵌音轨） */
  audio_filename?: string;
  lyrics_kind: 'link' | 'text'; lyrics_input: string; status: TaskStatus; project_id: string | null;
  stages: PipelineStage[]; progress: number; message: string; error: string | null; detail: string | null;
  warnings: string[];
  /** video: the first one (all a task made before several versions); videos: one per sound;
   *  audio: 只分离人声模式、输入没有视频时的伴奏音频 */
  outputs: { video?: { filename: string; url: string; label?: string }; videos?: BurnedVideo[]; audio?: { filename: string; url: string; label?: string } };
  calibration?: CalibrationRequest | null; calibration_confirmed?: boolean;
  /** AI readings by hand: waiting for the web chat's reply (the prompt: GET /api/tasks/{id}/readings/prompt) */
  readings_request?: { roundtrip_id: string; snapshot_id: string; lines: number; chars: number } | null;
  processing?: { ai_provider: string | null; ai_readings: boolean; separate: boolean; audio_readings?: boolean } | null;
  /** the project was deleted in the detailed mode: no links to it any more */
  project_deleted?: boolean;
  /** the subtitle style and video settings bound to this task */
  style_label?: string; style_colors?: string[];
  video?: { auto_export: boolean; video_audio: AudioVersion[]; vocal_keep_pct: number; quality: 'standard' | 'high' } | null;
}

/** The sound of a karaoke video: 原唱, 伴唱 (vocals removed), 人声 n% (lowered), 无声 — one video each. */
export type AudioVersion = 'original' | 'instrumental' | 'mix' | 'none';
export interface BurnedVideo { filename: string; url: string; label: string; version: AudioVersion }

/** GET /api/update: a newer version? (``enabled`` false: the check is off in the settings) */
export interface UpdateInfo {
  enabled?: boolean;
  current: string;
  latest?: string | null;
  newer?: boolean;
  /** a portable package (updated with its 更新.bat / 更新.command) */
  portable?: boolean;
  updater?: string | null;
  url?: string;
  error?: string | null;
}
