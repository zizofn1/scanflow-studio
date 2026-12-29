import type { ConcretePipelineLang } from '../utils/lang';

export type SpaceId = 'library' | 'browse' | 'tagged' | 'jobs' | 'discover' | 'studio' | 'glossaries' | 'dataset' | 'settings';

export interface CatalogTagEntry {
  tag: string;
  title?: string;
  url?: string;
  cover?: string;
  source?: string;
  author?: string;
  lang?: string;
  chapters_count?: number;
  latest_chapter?: string;
  updated_at?: string;
}

import type { LangCode, PipelineLang } from '../utils/lang';
export type { LangCode, PipelineLang };
export type SearchSource = 'all' | 'webtoons_en' | 'webtoons_zh' | 'naver_kr' | 'mangadex';
export type StudioViewMode = 'webtoon' | 'lecture' | 'editor' | 'grid' | 'single';

export interface HealthStatus {
  online: boolean;
  bridgeOnline: boolean;
  llamaOnline: boolean;
  llamaModel?: string;
  llamaSlots?: number;
  capturesCount: number;
  lastChecked: number;
}

export interface ReadingProgressEntry {
  pct: number;
  updated_at: string;
}

export interface RecentReadItem {
  folder: string;
  series: string;
  title: string;
  pct: number;
  updated_at: string;
}

export interface ReadingState {
  progress: Record<string, ReadingProgressEntry>;
  recent_reads: RecentReadItem[];
}

export interface ImagesIntegrity {
  complete: boolean;
  requested: number;
  saved: number;
  failed: number;
  corrupt: number;
  checked_at: string;
}

export interface RepairStats {
  reused_count: number;
  newly_translated_needed: number;
  recovered_ocr_count: number;
  unrecovered_prev_count: number;
}

export type ChapterPipelineState = 'clean' | 'partial' | 'completed';

export interface CaptureSummary {
  folder: string;
  title: string;
  series: string;
  chapter: string;
  category?: string;
  url: string;
  lang: string; // canonical 'kr' | 'zh' | 'en' (or legacy aliases)
  image_count: number;
  has_prepared: boolean;
  has_ocr: boolean;
  has_translation: boolean;
  has_typeset: boolean;
  has_translated_vault?: boolean;
  has_prev_translations?: boolean;
  translated_pages_count?: number;
  pipeline_state?: ChapterPipelineState;
  in_dataset: boolean;
  cover_url: string;
  updated_at?: string;
  drive_status?: string;
  drive_file_id?: string;
  drive_verify_reason?: string;
  drive_synced_at?: string;
  read_confirmed_at?: number | null;
  local_images_purged?: boolean;
  images_incomplete?: boolean;
  images_integrity?: ImagesIntegrity | null;
}

export interface PersistedLibrarySeries {
  name: string;
  cover_url?: string;
  local_cover_file?: string;
  source_url?: string;
  source_id?: string;
  lang?: string;
  category?: string;
  adult?: boolean;
  synopsis?: string;
  added_at?: string;
  updated_at?: string;
}

export interface SeriesGroup {
  id: string;
  name: string;
  lang: LangCode;
  category?: string;
  coverUrl: string;
  chapters: CaptureSummary[];
  latestChapters: CaptureSummary[];
  totalChapters: number;
  inDatasetCount: number;
  translatedCount: number;
  sourceUrl?: string;
  sourceId?: string;
  synopsis?: string;
  adult?: boolean;
  catalogTag?: string;
  catalogTagKey?: string;
  isPersisted?: boolean;
  origin?: 'local' | 'persisted' | 'tagged';
}

export interface CaptureImageItem {
  filename: string;
  url: string;
  debug_url?: string;
  translated_url?: string;
  width?: number;
  height?: number;
  isSmallAd?: boolean;
}

export interface OcrBubble {
  id?: string;
  bubble_box: [number, number, number, number]; // [x1, y1, x2, y2] in natural image pixels
  text: string;
  translation: string;
  needs_review?: boolean;
  review_reason?: string;
  skip?: boolean;
  is_sfx?: boolean;
  confidence?: number;
  edited_by?: 'user' | 'auto' | string;
}

export interface CapturePageData {
  page_idx: number;
  filename: string;
  bubbles: OcrBubble[];
}

export interface CaptureDetail {
  ok: boolean;
  folder: string;
  title: string;
  series?: string;
  chapter?: string;
  category?: string;
  url: string;
  lang: string;
  using_prepared: boolean;
  has_ocr?: boolean;
  has_translation?: boolean;
  has_typeset?: boolean;
  has_translated_vault?: boolean;
  has_prev_translations?: boolean;
  ocr_bubble_count?: number;
  translated_bubble_count?: number;
  translated_pages_count?: number;
  read_confirmed_at?: number | null;
  pipeline_state?: ChapterPipelineState;
  images_incomplete?: boolean;
  images_integrity?: ImagesIntegrity | null;
  images: CaptureImageItem[];
  ocr_pages: CapturePageData[];
  translated_pages: CapturePageData[];
}

export interface MangaSearchResult {
  title: string;
  url: string;
  cover: string;
  source: Exclude<SearchSource, 'all'>;
  source_label: string;
  lang: LangCode;
  author?: string;
  chapters_count?: number;
  latest_chapter?: string;
  description?: string;
}

export interface MangaChapterAlternate {
  url: string;
  title?: string;
  group?: string;
  date?: string;
  is_official?: boolean;
}

export interface MangaChapterListing {
  title: string;
  chapter: string;
  url: string;
  date?: string;
  group?: string;
  is_official?: boolean;
  alternates?: MangaChapterAlternate[];
}

export type SearchSourceStatusState = 'ok' | 'cf' | 'fail';

export interface SearchSourceStatus {
  id: string;
  label: string;
  status: SearchSourceStatusState;
  count: number;
  latency_ms: number;
  cloudflare_blocked?: boolean;
  reason?: string;
}

export interface MangaSearchResponse {
  ok: boolean;
  query?: string;
  count: number;
  results: MangaSearchResult[];
  source_status?: Record<string, SearchSourceStatus>;
}

export interface MangaChaptersResponse {
  ok: boolean;
  title: string;
  series_url: string;
  total?: number;
  chapters: MangaChapterListing[];
  cloudflare_blocked?: boolean;
  synopsis?: string;
  description?: string;
  cached?: boolean;
  cache_source?: string;
  cached_at?: number;
  cache_age_sec?: number;
  error?: string;
}

export interface CompletedStreamPage {
  page_idx: number;
  file: string;
  url: string;
  bubbles?: OcrBubble[];
}

export interface PipelineJobEvent {
  job_id: string;
  folder: string;
  status: 'running' | 'done' | 'error' | 'cancelled';
  stage: string;
  message: string;
  current: number;
  total: number;
  pct: number;
  elapsed_sec: number;
  elapsed_s?: number;
  started_at?: number | null;
  finished_at?: number | null;
  step_timings?: Record<string, number>;
  eta_sec: number | null;
  completed_pages: CompletedStreamPage[];
  repair_stats?: RepairStats | null;
  error?: string | null;
}

export type GlossaryMode = 'off' | 'after' | 'before';

export interface PipelineRequest {
  folder: string;
  lang: PipelineLang;
  series: string | null;
  auto_stitch: boolean;
  run_ocr: boolean;
  run_translate: boolean;
  run_typeset: boolean;
  stream_pages: boolean;
  resume?: boolean;
  reset_existing?: boolean;
  ctx_window?: number;
  workers?: number;
  overwrite_manual_edits?: boolean;
  flagged_only?: boolean;
  bypass_tm_cache?: boolean;
  repair_from_prev?: boolean;
  glossary_mode?: GlossaryMode;
}

export type GlossaryGender = 'male' | 'female' | 'neutral' | 'M' | 'F' | 'N/A';

export interface GlossaryEntryObject {
  ar: string;
  gender?: GlossaryGender;
  type?: string;
  aliases?: string[];
  hits?: number;
  context_sentence?: string;
}

export type GlossaryEntryValue = string | GlossaryEntryObject;

export interface GlossaryData {
  series: string;
  entries: Record<string, GlossaryEntryValue>;
  private?: boolean;
}

export interface AutoGlossaryDraftResponse {
  ok: boolean;
  draft: boolean;
  engine?: string;
  series: string;
  folder?: string;
  added: number;
  count: number;
  quarantined_count?: number;
  draft_entries: Record<string, GlossaryEntryValue>;
  existing_entries?: Record<string, GlossaryEntryValue>;
  private?: boolean;
}

export interface PendingGlossaryDraft {
  series: string;
  folder: string;
  entries: Record<string, GlossaryEntryValue>;
  private?: boolean;
}

export interface DatasetSample {
  id: string;
  folder: string;
  series: string;
  chapter: string;
  category?: string;
  lang: LangCode;
  page_idx: number;
  crop_url: string;
  ocr_text: string;
  ground_truth: string;
  confidence: number;
  verified: boolean;
  bubble_box?: [number, number, number, number];
}

export interface DatasetChapterSummary {
  folder: string;
  series: string;
  chapter: string;
  category?: string;
  crops: number;
  bubbles: number;
  pages: number;
  tr_pairs: number;
}

export interface DatasetStats {
  total_crops: number;
  total_chapters: number;
  verified_count: number;
  by_lang: {
    KR: number;
    CN: number;
    EN: number;
  };
  chapters?: DatasetChapterSummary[];
  samples: DatasetSample[];
}

export interface CategoryLangCounts {
  kr: number;
  cn: number;
  en: number;
  total: number;
}

export interface CategoryMatrixEntry {
  chapters: CategoryLangCounts;
  series: CategoryLangCounts;
}

export interface CategorySeriesItem {
  series: string;
  series_key: string;
  dir_rel: string;
  lang: 'kr' | 'cn' | 'en' | string;
  chapters: number;
  from_v1: boolean;
  source_type: 'auto_v1' | 'auto_direct' | 'samples' | 'library' | string;
  category: string;
  drive_synced?: boolean;
  offloaded_chapters?: number;
}

export interface DatasetCategoryProgressResponse {
  ok: boolean;
  categories: Array<{
    id: string;
    label: string;
    targets: CategoryLangCounts;
  }>;
  library_matrix: Record<string, CategoryMatrixEntry>;
  dataset_matrix: Record<string, CategoryMatrixEntry>;
  library_series_by_category?: Record<string, CategorySeriesItem[]>;
  dataset_series_by_category?: Record<string, CategorySeriesItem[]>;
  skipped_invalid_zips?: number;
  totals: {
    targets: CategoryLangCounts;
    library: {
      chapters: CategoryLangCounts;
      series: CategoryLangCounts;
      uncategorized_chapters: number;
      classified_chapters?: number;
      classified_pct?: number;
      uncategorized_pct?: number;
      total_pct?: number;
      pct: number;
    };
    dataset: {
      chapters: CategoryLangCounts;
      series: CategoryLangCounts;
      uncategorized_chapters: number;
      classified_chapters?: number;
      classified_pct?: number;
      uncategorized_pct?: number;
      total_pct?: number;
      skipped_invalid_zips?: number;
      pct: number;
    };
  };
}

export interface AutoSeriesCategoryUpdateResponse {
  ok: boolean;
  category: string;
  updated_v1_series: number;
  updated_direct_series: number;
  updated_zips: number;
  updated_samples: number;
  updated_library_series: number;
  skipped_corrupt_zips: string[];
  progress: DatasetCategoryProgressResponse;
}

export interface SeriesFlaggedChapterInfo {
  flagged: number;
  first_flagged_page_idx: number | null;
  manual_edits?: number;
}

export interface SeriesFlaggedResponse {
  ok: boolean;
  total_flagged: number;
  chapters: Record<string, SeriesFlaggedChapterInfo>;
}

export interface SyncManualEditsResponse {
  ok: boolean;
  exported: number;
  added: number;
  total_pairs: number;
  chapters_scanned: number;
  path?: string;
}

export interface OpenChapterOptions {
  flaggedOnly?: boolean;
  pageIdx?: number;
}

export interface ToastItem {
  id: string;
  title: string;
  description?: string;
  variant: 'info' | 'success' | 'warning' | 'error';
}

export interface ActivityLogEntry {
  id: string;
  timestamp: string;
  level: 'info' | 'success' | 'warn' | 'error';
  source: string;
  message: string;
}

export type LlmProfileId = 'turbo' | 'q8' | 'quality';
export type LlmSlots = 2 | 4 | 6;

export interface LlmProfileInfo {
  id: LlmProfileId;
  label: string;
  model_name: string;
  model_path: string;
  slots: number;
  ctx_size: number;
  description: string;
  available: boolean;
  resolved_path: string;
  size_bytes: number;
}

export interface LlamaLiveInfo {
  online: boolean;
  url: string;
  model_path: string;
  total_slots: number;
  detected_profile: LlmProfileId | null;
}

export interface MemoryStats {
  backend_ram_mb: number;
  llm_ram_mb: number;
  llm_running: boolean;
  llm_pid: number | null;
  ocr_loaded_count: number;
  system_used_mb: number;
  system_total_mb: number;
  system_percent: number;
}

export interface FreeMemoryResponse {
  ok: boolean;
  status: string;
  before_mb: number;
  after_mb: number;
  freed_mb: number;
  llm_stopped: boolean;
  ocr_unloaded: number;
  memory: MemoryStats;
}

export interface LlmActionResponse {
  ok: boolean;
  already_running?: boolean;
  stopped?: boolean;
  pid?: number | null;
  profile?: LlmProfileId;
  slots?: number;
  model_path?: string;
  total_slots?: number;
  memory?: MemoryStats;
}

export interface SystemRestartResponse {
  ok: boolean;
  status: string;
  settings: AppSettings;
  exit_code: number;
}

export interface StorageBreakdown {
  captures: {
    bytes: number;
    chapters: number;
    compactable_chapters: number;
    reclaimable_raw_bytes: number;
    reclaimable_raw_files: number;
  };
  ov_cache: {
    bytes: number;
    files: number;
    dead_cl_cache_count: number;
    dead_cl_cache_bytes: number;
    blob_count: number;
    blob_bytes: number;
  };
  auto_dataset: {
    bytes: number;
    files: number;
  };
  training_dataset: {
    bytes: number;
    files: number;
  };
  jobs_state: {
    bytes: number;
    exists: boolean;
  };
  thumbs_cache: {
    bytes: number;
    files: number;
  };
  tm_cache: {
    bytes: number;
    entries: number;
    exists: boolean;
  };
  total_tracked_bytes: number;
}

export interface CapturesDiskUsage {
  captures_dir: string;
  purge_after_days: number;
  auto_purge_enabled: boolean;
  total_bytes: number;
  vault_bytes: number;
  images_bytes: number;
  json_bytes: number;
  total_chapters: number;
  purged_chapters: number;
  active_chapters: number;
  eligible_for_purge_count: number;
  eligible_reclaimable_bytes: number;
  breakdown?: StorageBreakdown;
}

export interface CompactVaultChapterItem {
  folder: string;
  redundant_raw_count: number;
  reclaimable_bytes: number;
}

export interface CompactVaultsResponse {
  ok: boolean;
  dry_run: boolean;
  chapters_count: number;
  redundant_files?: number;
  removed_files?: number;
  reclaimable_bytes: number;
  reclaimed_bytes: number;
  chapters?: CompactVaultChapterItem[];
  errors?: Array<{ folder: string; error: string }>;
}

export interface PruneOvCacheResponse {
  ok: boolean;
  dry_run: boolean;
  removed_files: number;
  freed_bytes: number;
  cache_dir: string;
}

export interface TmCacheEntry {
  key: string;
  src: string;
  ar: string;
  lang: string;
  model: string;
  updated_at: string;
  legacy: boolean;
}

export interface TmCacheListResponse {
  ok: boolean;
  total: number;
  filtered_total: number;
  limit: number;
  offset: number;
  size_bytes: number;
  legacy_untagged_count: number;
  models: Record<string, number>;
  entries: TmCacheEntry[];
}

export type TmCachePurgeMode = 'model' | 'legacy' | 'all';

export interface TmCachePurgeResponse {
  ok: boolean;
  mode: TmCachePurgeMode;
  model?: string | null;
  removed: number;
  remaining: number;
}

export interface AvailableNerModel {
  filename: string;
  label?: string;
  engine?: 'gliner';
  model_key?: string;
  size_mb: number;
  recommended: boolean;
  zero_swap?: boolean;
  langs?: string[];
}

export interface AppSettings {
  llm_profile: LlmProfileId;
  llm_slots: LlmSlots;
  ner_model?: string;
  auto_purge_enabled: boolean;
  purge_after_days: number;
  vlm_ocr_fallback?: boolean;
}

export interface SettingsResponse {
  ok: boolean;
  settings: AppSettings;
  ner_model?: string;
  available_ner_models?: AvailableNerModel[];
  resolved_ner_model?: string | null;
  vlm_ocr_available?: boolean;
  profiles: Record<LlmProfileId, LlmProfileInfo>;
  llama_live: LlamaLiveInfo;
  disk_usage: CapturesDiskUsage;
  restart_required?: boolean;
}

export interface GlossaryAuditIssue {
  key: string;
  ar: string;
  code: string;
  message: string;
}

export interface GlossaryAuditResponse {
  ok: boolean;
  series: string;
  private?: boolean;
  total: number;
  issue_count: number;
  issues: GlossaryAuditIssue[];
}

export interface BackupVerifyResponse {
  ok: boolean;
  valid: boolean;
  file_count: number;
  files: string[];
  skipped_count?: number;
  manifest?: Record<string, unknown> | null;
}

export interface BackupRestoreResponse {
  ok: boolean;
  restored_count: number;
  files: string[];
}

export interface LlmSwitchResponse {
  ok: boolean;
  settings: AppSettings;
  llama_live: LlamaLiveInfo;
  restart_required: boolean;
  memory: MemoryStats;
}

export interface PurgePreviewItem {
  folder: string;
  title: string;
  series: string;
  chapter: string;
  read_confirmed_at: number;
  age_days: number;
  reclaimable_bytes: number;
  kept_bytes: number;
  drive_synced: boolean;
}

export interface PurgeKeepItem {
  folder: string;
  title: string;
  series: string;
  chapter: string;
  total_bytes: number;
  reason: 'already_purged' | 'not_confirmed_read' | 'within_retention_window';
  days_remaining: number | null;
}

export interface PurgePreviewResponse {
  ok: boolean;
  purge_after_days: number;
  auto_purge_enabled: boolean;
  to_purge_count: number;
  to_keep_count: number;
  reclaimable_bytes: number;
  kept_bytes: number;
  total_bytes: number;
  to_purge: PurgePreviewItem[];
  to_keep: PurgeKeepItem[];
}

export interface PurgeExecuteResponse {
  ok: boolean;
  skipped: boolean;
  reason?: string;
  purged: string[];
  count: number;
  freed_bytes: number;
  purge_after_days?: number;
  disk_usage?: CapturesDiskUsage;
}

export type SiteHealthStatus = 'ok' | 'cf' | 'fail' | 'unknown';
export type SiteStageStatus = 'ok' | 'cf' | 'fail' | 'skipped' | 'unknown';

export interface SiteStageResult {
  status: SiteStageStatus;
  count: number;
  latency_ms: number;
  reason: string;
  sample_url?: string;
  bytes?: number;
}

export interface SiteHealthEntry {
  key: string;
  id: string;
  label: string;
  host: string;
  origin: string;
  needs_browser_session: boolean;
  status: SiteHealthStatus;
  count: number;
  latency_ms: number;
  reason: string;
  checked_at: string | null;
  stages: {
    browse: SiteStageResult;
    chapters: SiteStageResult;
    extract: SiteStageResult;
    download: SiteStageResult;
  };
}

export interface SitesHealthSummary {
  total: number;
  ok: number;
  cf: number;
  fail: number;
  unknown: number;
}

export interface SitesHealthResponse {
  ok: boolean;
  running?: boolean;
  updated_at: string | null;
  summary: SitesHealthSummary;
  sites: SiteHealthEntry[];
}

export interface AutoCollectorArchiveItem {
  series: string;
  filename: string;
  title: string;
  chapter: string;
  lang: string;
  category?: string;
  total_pages: number;
  total_bubbles: number;
  size_mb: number;
  download_url: string;
  drive_synced?: boolean;
  drive_file_id?: string;
  local_status?: 'full' | 'images_purged' | 'offloaded_deleted';
}

export interface AutoCollectorListResponse {
  ok: boolean;
  total_archives: number;
  total_mb: number;
  drive_synced_count?: number;
  offloaded_count?: number;
  items: AutoCollectorArchiveItem[];
}

export interface AutoCollectorProcessRequest {
  title: string;
  url: string;
  series: string;
  chapter: string;
  lang: ConcretePipelineLang;
  category?: string;
  auto_stitch: boolean;
  webp_quality?: number;
  skip_existing?: boolean;
  offload_to_drive?: boolean;
  images: Array<{ url: string }>;
}

export interface AutoCollectorProcessResponse {
  ok: boolean;
  skipped?: boolean;
  series: string;
  filename: string;
  category?: string;
  total_pages: number;
  total_bubbles: number;
  zip_bytes: number;
  download_url: string;
  drive_status?: string;
  drive_file_id?: string;
  local_status?: 'full' | 'images_purged' | 'offloaded_deleted';
  reclaimed_bytes?: number;
  drive_error?: string;
}

export interface AutoDatasetDriveStatusResponse {
  ok: boolean;
  drive_authorized: boolean;
  auto_offload_enabled?: boolean;
  running?: boolean;
  local_total_count: number;
  local_direct_count: number;
  local_v1_count: number;
  local_total_bytes: number;
  local_direct_bytes: number;
  local_v1_bytes: number;
  drive_synced_count: number;
  offloaded_deleted_count: number;
  pending_upload_count: number;
  pending_upload_bytes: number;
  reclaimable_direct_bytes: number;
  reclaimable_v1_bytes: number;
  reclaimable_total_bytes: number;
}

export interface AutoDatasetOffloadResponse {
  ok: boolean;
  dry_run: boolean;
  include_v1: boolean;
  delete_local: boolean;
  delete_local_v1: boolean;
  total_zips: number;
  direct_count: number;
  v1_count: number;
  already_synced_count: number;
  to_upload_count: number;
  to_upload_bytes: number;
  reclaimable_direct_bytes: number;
  reclaimable_v1_bytes: number;
  reclaimable_bytes: number;
  uploaded_count: number;
  skipped_already_synced?: number;
  deleted_local_count: number;
  reclaimed_bytes: number;
  errors: Array<{ rel_path: string; error: string }>;
  status?: AutoDatasetDriveStatusResponse;
}

export interface AutoCollectorChapterRef {
  chapter: string;
  title: string;
  url?: string;
  mdId?: string;
}
