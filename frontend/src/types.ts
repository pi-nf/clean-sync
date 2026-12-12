export type OverallStatus = 'FULLY_BACKED_UP' | 'LOCAL_ONLY' | 'CLOUD_ONLY' | 'NEW';
export type MatchingStrictness = 'filename_only' | 'filename_and_size' | 'md5';
export type SourceMode = 'card' | 'staging';
export type SmartDeleteSourceMode = 'cloud_verified' | 'after_local_copy' | 'never';
export type ProgressJobType = 'scan' | 'copy' | 'smart_sync' | 'cloud_index' | 'local_scan' | 'upload_drive' | 'delete';
export type BackendJobType = ProgressJobType | 'mock_generate';

export interface CardFile {
  id?: number;
  card_path: string;
  rel_path: string;
  filename: string;
  file_size: number;
  extension: string;
  mtime: number;
  capture_date: string;
  md5?: string | null;
  match_mode?: MatchingStrictness | null;
  local_status: 'MATCHED' | 'MISSING';
  local_path?: string | null;
  local_md5?: string | null;
  gdrive_status: 'MATCHED' | 'MISSING';
  gdrive_id?: string | null;
  gdrive_link?: string | null;
  gdrive_md5?: string | null;
  overall_status: OverallStatus;
  last_scanned?: string;
}

export interface SummaryStats {
  total_files: number;
  total_bytes: number;
  fully_backed_up: number;
  fully_backed_up_bytes?: number;
  local_only: number;
  local_only_bytes?: number;
  cloud_only: number;
  cloud_only_bytes?: number;
  new_count: number;
  new_bytes?: number;
}

export interface PreviewStats {
  total_count: number;
  total_bytes: number;
  orphaned_count: number;
  orphaned_bytes: number;
  backed_up_pair_count: number;
  backed_up_pair_bytes: number;
  cleanable_count: number;
  cleanable_bytes: number;
}

export interface DriveInfo {
  mountpoint: string;
  device: string;
  label: string;
  fstype: string;
  opts: string;
  is_removable: boolean;
  has_dcim: boolean;
  is_backup_dest: boolean;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
  percent_used: number;
  total_gb: number;
  free_gb: number;
  used_gb: number;
}

export interface AppSettings {
  cfx_path: string;
  staging_path?: string;
  staging_paths?: string[] | string;
  staging_paths_list?: string[];
  active_source_mode?: SourceMode;
  local_backup_paths?: string[] | string;
  local_backup_paths_list?: string[];
  local_backup_path?: string;
  local_save_path?: string;
  gdrive_folder_ids?: string[] | string;
  gdrive_folder_ids_list?: string[];
  gdrive_folder_id?: string;
  gdrive_save_folder_id?: string;
  gdrive_search_entire_drive?: string;
  matching_strictness?: MatchingStrictness;
  stage2_integrity_enabled?: string;
  auto_scan_on_mount?: string;
  smart_delete_source_mode?: SmartDeleteSourceMode;
  local_cache_mode?: string;
  local_cache_min_free_gb?: string;
  clean_lowres_previews?: string;
  per_camera_routing?: string;
  remote_monitor_enabled?: string;
  remote_monitor_port?: string;
  remote_status_token?: string;
  discord_notify_enabled?: string;
  discord_webhook_url?: string;
  discord_mention_user_id?: string;
  last_scan_time?: string;
  local_folder_counts?: Record<string, number>;
  gdrive_folder_counts?: Record<string, number>;
}

export interface GDriveStatus {
  credentials_configured: boolean;
  credentials_path: string;
  authenticated: boolean;
  user_email: string;
  cached_files_count: number;
  can_upload?: boolean;
  scopes?: string[];
  gdrive_folder_counts?: Record<string, number>;
}

export interface LogItem {
  id: number;
  timestamp: string;
  level: string;
  message: string;
  details?: string | null;
}

export interface UploadQueueItem {
  id: string;
  card_path: string;
  label: string;
  is_staging: boolean;
  file_count: number;
  is_selection: boolean;
  queued_at: string;
}

export interface ProgressState {
  job_id?: string;
  active: boolean;
  title: string;
  current_file?: string;
  source_label?: string;
  source_path?: string;
  queue_remaining?: number;
  current?: number;
  total?: number;
  percent: number;
  detail?: string;
  phase?: string;
  speed_mb_s?: number;
  eta_seconds?: number;
  copied_bytes?: number;
  uploaded_bytes?: number;
  total_bytes?: number;
  freed_bytes?: number;
  source_freed_bytes?: number;
  previews_freed_bytes?: number;
  cache_evicted_bytes?: number;
  destination?: string;
  speed_history?: number[];
  speed_samples?: Array<{ percent: number; speed: number }>;
  file_list?: string[];
  active_files?: string[];
  completed_files?: string[];
  file_percents?: Record<string, number>;
  cancelling?: boolean;
  stop_mode?: 'graceful' | 'force';
  type?: ProgressJobType;
}

export interface FrozenDeleteFile {
  id?: number;
  card_path: string;
  rel_path: string;
  filename: string;
  file_size: number;
  overall_status: OverallStatus;
  local_status: 'MATCHED' | 'MISSING';
  local_path?: string | null;
  gdrive_status: 'MATCHED' | 'MISSING';
  gdrive_id?: string | null;
}

export interface FrozenDeleteSnapshot {
  snapshotId: number;
  cardPath: string;
  sourceMode: SourceMode;
  matchingStrictness: MatchingStrictness;
  isSelectionScoped: boolean;
  files: FrozenDeleteFile[];
}

export type ToastVariant = 'info' | 'success' | 'warning' | 'error';

export interface ToastMessage {
  id: string;
  variant: ToastVariant;
  title: string;
  detail?: string;
}

// ----------------- API Response Contracts ----------------- //

export interface ActiveJobStatus {
  active: boolean;
  job_id?: string;
  type: BackendJobType | null;
  description: string | null;
  target_path?: string;
  source_label?: string;
  started_at: string | null;
  last_progress: BackendSocketEvent | null;
}

export interface StatusApiResponse {
  busy: boolean;
  is_scanning: boolean;
  active_job: ActiveJobStatus;
  active_jobs?: ActiveJobStatus[];
  upload_queue?: UploadQueueItem[];
}

export interface ActiveCardApiResponse {
  card_path: string;
  is_mounted: boolean;
  drive_info: DriveInfo | null;
  source_mode?: SourceMode;
  staging_path?: string;
  staging_paths?: string[];
}

export interface DrivesApiResponse {
  drives: DriveInfo[];
}

export interface LocalSaveStorageInfo {
  path: string;
  total_bytes: number;
  used_bytes: number;
  free_bytes: number;
}

export interface LocalSaveStorageApiResponse {
  storage: LocalSaveStorageInfo | null;
}

export interface SettingsApiResponse {
  success?: boolean;
  settings: AppSettings;
  local_cache_count: number;
  gdrive_cache_count: number;
  local_folder_counts?: Record<string, number>;
  gdrive_folder_counts?: Record<string, number>;
}

export interface SummaryApiResponse {
  stats: SummaryStats;
  drive_info: DriveInfo | null;
  cfx_path: string;
  source_mode?: SourceMode;
  staging_path?: string;
  staging_paths?: string[];
  is_scanning: boolean;
  is_busy: boolean;
  active_job: ActiveJobStatus;
  active_jobs?: ActiveJobStatus[];
  local_cache_count: number;
  gdrive_cache_count: number;
  local_folder_counts?: Record<string, number>;
  gdrive_folder_counts?: Record<string, number>;
  matching_strictness?: MatchingStrictness;
  upload_queue?: UploadQueueItem[];
  local_save_storage?: LocalSaveStorageInfo | null;
  preview_stats?: PreviewStats | null;
}

export interface UploadQueueActionResponse {
  success: boolean;
  started: boolean;
  queued: boolean;
  already_queued: boolean;
  message: string;
  queue: UploadQueueItem[];
}

export interface FilesApiResponse {
  files: CardFile[];
}

export interface LogsApiResponse {
  logs: LogItem[];
}

export interface ActionAcceptedResponse {
  accepted?: boolean;
  success: boolean;
  job_id?: string;
  source_path?: string;
  source_label?: string;
  message?: string;
  error?: string;
  detail?: string;
  local_save_storage?: LocalSaveStorageInfo | null;
}

export interface SmartUploadResponse {
  success: boolean;
  started_jobs: Array<{ job_id: string; source_path: string; source_label: string }>;
  message: string;
}

export interface CacheEvictionResult {
  evicted_count: number;
  freed_bytes: number;
  verified_checked: number;
  skipped_unverified: number;
  errors: string[];
}

export interface CleanPreviewsResponse {
  success: boolean;
  result: { deleted_count: number; freed_bytes: number; errors: string[] };
  preview_stats?: PreviewStats | null;
  drive_info?: DriveInfo | null;
}

export interface VerificationReceipt {
  filename: string;
  size_bytes: number;
  created_at: string;
  row_count: number;
  action: string;
  source_label: string;
}

export interface ReceiptsApiResponse {
  receipts: VerificationReceipt[];
}

export interface GDriveAuthResponse {
  success: boolean;
  message?: string;
  error?: string;
  detail?: string;
}

export interface MockGenerateResponse {
  success: boolean;
  cfx_path: string;
  local_backup_path: string;
  files_created: number;
}

export interface BrowseFolderResponse {
  path: string | null;
}

export interface RemoteMonitorInfo {
  enabled: boolean;
  running: boolean;
  port: number;
  bound_host: string;
  tailscale_ip: string;
  token: string;
  api_url: string;
  mobile_url: string;
  last_error?: string | null;
}

// ----------------- WebSocket Discriminated Union ----------------- //

export interface CopyTaskResult {
  copied_count: number;
  skipped_identical_count?: number;
  collisions_count?: number;
  skipped_no_space_count?: number;
  disk_full?: boolean;
  total_files: number;
  copied_bytes: number;
  total_bytes: number;
  errors: string[];
  cancelled?: boolean;
}

export interface SmartSyncTaskResult {
  copied_count: number;
  uploaded_count: number;
  source_deleted_count: number;
  source_freed_bytes: number;
  previews_deleted_count: number;
  previews_freed_bytes: number;
  cache_evicted_count: number;
  cache_evicted_bytes: number;
  total_files: number;
  total_bytes: number;
  errors: string[];
  cancelled?: boolean;
}

export interface UploadTaskResult {
  uploaded_count: number;
  total_files: number;
  uploaded_bytes: number;
  total_bytes?: number;
  errors: string[];
  cancelled?: boolean;
  folders_completed?: number;
}

export interface CloudIndexResult {
  success: boolean;
  total_files: number;
  pruned_count?: number;
}

export interface DeleteTaskResult {
  deleted_count: number;
  freed_bytes: number;
  previews_deleted_count?: number;
  previews_freed_bytes?: number;
  errors: string[];
}

export type BackendSocketEvent =
  | {
      type: 'volume_mounted' | 'camera_card_detected' | 'volume_unmounted';
      drive: DriveInfo;
    }
  | {
      type: 'drive_released';
      mountpoint: string;
      message?: string;
    }
  | {
      type: 'active_card_updated';
      path: string;
    }
  | {
      type: 'scan_started';
      card_path: string;
    }
  | {
      type: 'scan_status';
      message: string;
    }
  | {
      type: 'card_scan_progress';
      current: number;
      total: number;
      percent: number;
      current_file: string;
      overall_status?: OverallStatus;
    }
  | {
      type: 'hashing_progress';
      current: number;
      total: number;
      current_file: string;
      message?: string;
    }
  | {
      type: 'scan_completed';
      card_path: string;
      stats: SummaryStats;
      preview_stats?: PreviewStats | null;
      total_files?: number;
      local_cache_count?: number;
      gdrive_cache_count?: number;
    }
  | {
      type: 'scan_error';
      error: string;
    }
  | {
      type: 'local_scan_started';
      message?: string;
    }
  | {
      type: 'local_scan_progress';
      current: number;
      total: number;
      percent: number;
      current_file?: string;
      dir_name?: string;
      message?: string;
    }
  | {
      type: 'local_scan_completed';
      indexed_count: number;
      local_cache_count: number;
      gdrive_cache_count?: number;
      local_folder_counts?: Record<string, number>;
      stats?: SummaryStats;
    }
  | {
      type: 'cloud_index_started';
      message?: string;
      search_entire_drive?: boolean;
    }
  | {
      type: 'cloud_index_status';
      message: string;
    }
  | {
      type: 'cloud_index_progress';
      folders_visited?: number;
      folders_queued?: number;
      files_indexed: number;
      message?: string;
    }
  | {
      type: 'cloud_index_completed';
      result?: CloudIndexResult;
      local_cache_count?: number;
      gdrive_cache_count?: number;
      gdrive_folder_counts?: Record<string, number>;
      stats?: SummaryStats;
    }
  | {
      type: 'cloud_index_error';
      error: string;
    }
  | {
      type: 'copy_started';
      job_id?: string;
      source_path?: string;
      source_label?: string;
      destination?: string;
    }
  | {
      type: 'copy_progress';
      job_id?: string;
      source_path?: string;
      source_label?: string;
      current_file: string;
      file_index: number;
      total_files: number;
      copied_bytes: number;
      total_bytes: number;
      speed_mb_s?: number;
      eta_seconds?: number;
      destination?: string;
      percent: number;
    }
  | {
      type: 'copy_completed';
      job_id?: string;
      source_path?: string;
      source_label?: string;
      card_path?: string;
      cancelled?: boolean;
      result?: CopyTaskResult;
      stats?: SummaryStats;
      local_cache_count?: number;
      local_folder_counts?: Record<string, number>;
      local_save_storage?: LocalSaveStorageInfo | null;
    }
  | {
      type: 'copy_error';
      job_id?: string;
      source_path?: string;
      source_label?: string;
      error: string;
    }
  | {
      type: 'smart_sync_started';
      job_id?: string;
      source_path?: string;
      source_label?: string;
      destination?: string;
      delete_source_mode?: SmartDeleteSourceMode;
      local_cache_mode?: boolean;
    }
  | {
      type: 'smart_sync_progress';
      job_id?: string;
      source_path?: string;
      source_label?: string;
      phase?: string;
      current_file: string;
      file_index: number;
      copied_count?: number;
      uploaded_count?: number;
      total_files: number;
      copied_bytes?: number;
      uploaded_bytes?: number;
      total_bytes: number;
      source_freed_bytes?: number;
      source_deleted_count?: number;
      previews_freed_bytes?: number;
      cache_evicted_bytes?: number;
      speed_mb_s?: number;
      eta_seconds?: number;
      percent: number;
      destination?: string;
    }
  | {
      type: 'smart_sync_completed';
      job_id?: string;
      source_path?: string;
      source_label?: string;
      card_path?: string;
      cancelled?: boolean;
      result?: SmartSyncTaskResult;
      stats?: SummaryStats | null;
      drive_info?: DriveInfo | null;
      preview_stats?: PreviewStats | null;
      local_cache_count?: number;
      gdrive_cache_count?: number;
      local_folder_counts?: Record<string, number>;
      gdrive_folder_counts?: Record<string, number>;
      local_save_storage?: LocalSaveStorageInfo | null;
    }
  | {
      type: 'smart_sync_error';
      job_id?: string;
      source_path?: string;
      source_label?: string;
      error: string;
    }
  | {
      type: 'cache_eviction_progress';
      current_file: string;
      evicted_count: number;
      freed_bytes: number;
      target_bytes: number;
    }
  | {
      type: 'cache_eviction_completed';
      result: CacheEvictionResult;
      local_cache_count?: number;
      local_save_storage?: LocalSaveStorageInfo | null;
      stats?: SummaryStats | null;
    }
  | {
      type: 'previews_cleaned';
      card_path: string;
      result: { deleted_count: number; freed_bytes: number; errors: string[] };
      preview_stats?: PreviewStats | null;
      drive_info?: DriveInfo | null;
    }
  | {
      type: 'gdrive_upload_started';
      source_path?: string;
      source_label?: string;
      queue?: UploadQueueItem[];
    }
  | {
      type: 'gdrive_upload_progress';
      current_file: string;
      source_path?: string;
      source_label?: string;
      queue_remaining?: number;
      file_list?: string[];
      active_files?: string[];
      completed_files?: string[];
      file_percents?: Record<string, number>;
      file_index: number;
      total_files: number;
      uploaded_bytes: number;
      total_bytes: number;
      speed_mb_s?: number;
      eta_seconds?: number;
      percent: number;
      destination?: string;
    }
  | {
      type: 'gdrive_upload_queue_updated';
      queue: UploadQueueItem[];
    }
  | {
      type: 'gdrive_upload_completed';
      card_path?: string;
      cancelled?: boolean;
      result?: UploadTaskResult;
      stats?: SummaryStats;
      drive_info?: DriveInfo | null;
      gdrive_cache_count?: number;
      gdrive_folder_counts?: Record<string, number>;
      upload_queue?: UploadQueueItem[];
    }
  | {
      type: 'gdrive_upload_error';
      error: string;
    }
  | {
      type: 'delete_started';
      total_files: number;
    }
  | {
      type: 'delete_progress';
      current_file: string;
      file_index: number;
      total_files: number;
      percent: number;
      freed_bytes: number;
    }
  | {
      type: 'files_deleted_from_card';
      status: 'completed' | 'partial_error' | 'error';
      partial_error: boolean;
      result: DeleteTaskResult;
      stats?: SummaryStats;
      drive_info?: DriveInfo | null;
      preview_stats?: PreviewStats | null;
      card_path: string;
    }
  | {
      type: 'delete_error';
      error: string;
      card_path?: string;
    }
  | {
      type: 'file_status_updated';
      file: Partial<CardFile> & { rel_path: string; overall_status: OverallStatus };
    };
