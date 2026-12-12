import { useState, useEffect, useCallback, useMemo, useRef, useSyncExternalStore } from 'react';
import { ApiError, apiDelete, apiGet, apiPost, getAppToken } from '../api/client';
import { useBackendSocket } from './useBackendSocket';
import { formatBytes } from '../utils/formatters';
import { needsCloudUpload, needsLocalCopy } from '../utils/fileFilters';
import type {
  ActionAcceptedResponse,
  ActiveCardApiResponse,
  ActiveJobStatus,
  AppSettings,
  BackendSocketEvent,
  BrowseFolderResponse,
  CacheEvictionResult,
  CardFile,
  CleanPreviewsResponse,
  DriveInfo,
  DrivesApiResponse,
  FilesApiResponse,
  FrozenDeleteSnapshot,
  GDriveAuthResponse,
  GDriveStatus,
  LocalSaveStorageApiResponse,
  LocalSaveStorageInfo,
  LogItem,
  LogsApiResponse,
  MatchingStrictness,
  MockGenerateResponse,
  PreviewStats,
  ProgressJobType,
  ProgressState,
  ReceiptsApiResponse,
  SettingsApiResponse,
  SmartDeleteSourceMode,
  SmartUploadResponse,
  SourceMode,
  StatusApiResponse,
  SummaryApiResponse,
  SummaryStats,
  ToastMessage,
  ToastVariant,
  UploadQueueActionResponse,
  UploadQueueItem,
  VerificationReceipt,
} from '../types';

export interface ProgressStore {
  subscribe: (listener: () => void) => () => void;
  getSnapshot: () => ProgressState[];
  dismiss: (jobKey?: string) => void;
  cancel: (jobType: ProgressJobType, mode?: 'graceful' | 'force', jobId?: string) => void;
}

export function useLiveProgress(store: ProgressStore): ProgressState[] {
  return useSyncExternalStore(store.subscribe, store.getSnapshot, store.getSnapshot);
}

const PROGRESS_JOB_ORDER: ProgressJobType[] = [
  'scan',
  'local_scan',
  'cloud_index',
  'smart_sync',
  'copy',
  'upload_drive',
  'delete',
];

function normKey(path?: string | null): string {
  return (path || '').replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

export function sameNormalizedPath(a?: string | null, b?: string | null): boolean {
  if (!a || !b) return false;
  const norm = (s: string) => s.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
  return norm(a) === norm(b);
}

const EMPTY_STATS: SummaryStats = {
  total_files: 0,
  total_bytes: 0,
  fully_backed_up: 0,
  local_only: 0,
  cloud_only: 0,
  new_count: 0,
};

const copyZeroDipByJob = new Map<string, { copiedBytes: number; firstZeroAt: number }>();

function resolveCopySpeedSample(
  jobId: string,
  prevSpeed: number | undefined,
  prevCopiedBytes: number | undefined,
  rawSpeed: number,
  copiedBytes: number | undefined,
  currentFile: string | undefined
): number {
  const prevSpd = typeof prevSpeed === 'number' && Number.isFinite(prevSpeed) ? prevSpeed : 0;
  if (rawSpeed > 0) {
    copyZeroDipByJob.delete(jobId);
    return rawSpeed;
  }

  const sameByteOffset =
    typeof copiedBytes === 'number' &&
    typeof prevCopiedBytes === 'number' &&
    copiedBytes <= prevCopiedBytes &&
    copiedBytes > 0;

  if (!sameByteOffset || prevSpd <= 0) {
    copyZeroDipByJob.delete(jobId);
    return rawSpeed;
  }

  if (typeof currentFile === 'string' && currentFile.startsWith('Verifying ')) {
    return prevSpd;
  }

  const now = Date.now();
  const existing = copyZeroDipByJob.get(jobId);
  if (!existing || existing.copiedBytes !== copiedBytes) {
    copyZeroDipByJob.set(jobId, { copiedBytes, firstZeroAt: now });
    return prevSpd;
  }

  return now - existing.firstZeroAt < 2500 ? prevSpd : 0;
}

function appendPinnedSpeedSample(
  prevSamples: Array<{ percent: number; speed: number }> | undefined,
  rawPct: number,
  rawSpeed: number
): Array<{ percent: number; speed: number }> {
  const pct = Math.min(100, Math.max(0, Number.isFinite(rawPct) ? rawPct : 0));
  const spd = Number.isFinite(rawSpeed) && rawSpeed >= 0 ? rawSpeed : 0;
  const base = Array.isArray(prevSamples) ? prevSamples : [];

  if (base.length === 0) {
    if (spd <= 0 && pct <= 0) {
      return [];
    }
    return pct > 0
      ? [
          { percent: 0, speed: spd },
          { percent: pct, speed: spd },
        ]
      : [{ percent: 0, speed: spd }];
  }

  const last = base[base.length - 1];
  // Avoid drawing vertical 0 MB/s flatline drops at an identical/non-advancing progress offset.
  if (spd <= 0 && last.speed > 0 && pct <= last.percent) {
    return base;
  }

  if (pct < last.percent) {
    const trimmed = base.filter((s) => s.percent <= pct);
    if (
      spd <= 0 &&
      trimmed.length > 0 &&
      trimmed[trimmed.length - 1].speed > 0 &&
      pct <= trimmed[trimmed.length - 1].percent
    ) {
      return trimmed;
    }
    trimmed.push({ percent: pct, speed: spd });
    return trimmed;
  }

  if (base.length === 1 && pct === last.percent) {
    return [{ percent: pct, speed: spd > 0 ? spd : last.speed }];
  }

  const bucket = Math.floor(pct * 2);
  if (base.length >= 2 && Math.floor(last.percent * 2) === bucket) {
    const next = base.slice(0, -1);
    next.push({ percent: pct, speed: spd });
    return next;
  }

  return [...base, { percent: pct, speed: spd }];
}

function computeStatsFromFiles(fileList: CardFile[]): SummaryStats {
  let total_bytes = 0;
  let fully_backed_up = 0;
  let fully_backed_up_bytes = 0;
  let local_only = 0;
  let local_only_bytes = 0;
  let cloud_only = 0;
  let cloud_only_bytes = 0;
  let new_count = 0;
  let new_bytes = 0;

  for (const f of fileList) {
    const sz = f.file_size || 0;
    total_bytes += sz;
    if (f.overall_status === 'FULLY_BACKED_UP') {
      fully_backed_up += 1;
      fully_backed_up_bytes += sz;
    } else if (f.overall_status === 'LOCAL_ONLY') {
      local_only += 1;
      local_only_bytes += sz;
    } else if (f.overall_status === 'CLOUD_ONLY') {
      cloud_only += 1;
      cloud_only_bytes += sz;
    } else {
      new_count += 1;
      new_bytes += sz;
    }
  }

  return {
    total_files: fileList.length,
    total_bytes,
    fully_backed_up,
    fully_backed_up_bytes,
    local_only,
    local_only_bytes,
    cloud_only,
    cloud_only_bytes,
    new_count,
    new_bytes,
  };
}

function safeRatioPercent(current?: number, total?: number, fallback = 0): number {
  if (
    typeof current !== 'number' ||
    typeof total !== 'number' ||
    !Number.isFinite(current) ||
    !Number.isFinite(total) ||
    total <= 0
  ) {
    return fallback;
  }
  return Math.min(100, Math.max(0, Math.round((current / total) * 100)));
}

function safePercentValue(percent?: number, current?: number, total?: number): number {
  if (typeof percent === 'number' && Number.isFinite(percent)) {
    return Math.min(100, Math.max(0, percent));
  }
  return safeRatioPercent(current, total, 0);
}

interface CopyActionOptions {
  overrideFiles?: string[];
  selectedCount: number;
  selectedMissingLocalFiles: CardFile[];
  onClearSelection: () => void;
  allowAnySource?: boolean;
  cardPathOverride?: string;
}

interface SmartUploadActionOptions {
  cardPath?: string;
  cardPaths?: string[];
  files?: string[] | null;
  deleteSourceMode?: SmartDeleteSourceMode;
  localCacheMode?: boolean;
  localCacheMinFreeGb?: number;
  cleanLowresPreviews?: boolean;
  onClearSelection?: () => void;
}

interface UploadActionOptions {
  overrideFiles?: string[];
  selectedCount: number;
  selectedMissingCloudFiles: CardFile[];
  onClearSelection: () => void;
  onRequireSettings: () => void;
}

export interface UseCardDataCallbacks {
  onDeleteJobSettled?: () => void;
  onCardPathChanged?: (nextCardPath: string) => void;
  onFilesUpdated?: (nextFiles: CardFile[]) => void;
}

export function useCardData(callbacks?: UseCardDataCallbacks) {
  const [settings, setSettings] = useState<AppSettings>({
    cfx_path: '',
    staging_path: '',
    staging_paths: [],
    staging_paths_list: [],
    active_source_mode: 'card',
    local_backup_paths: [],
    local_backup_path: '',
    gdrive_folder_ids: [],
    gdrive_folder_id: '',
    gdrive_search_entire_drive: 'false',
    matching_strictness: 'filename_only',
    stage2_integrity_enabled: 'false',
    auto_scan_on_mount: 'true',
    smart_delete_source_mode: 'cloud_verified',
    local_cache_mode: 'false',
    local_cache_min_free_gb: '15',
    clean_lowres_previews: 'true',
  });

  const [sourceMode, setSourceModeState] = useState<SourceMode>('card');
  const sourceModeRef = useRef<SourceMode>('card');
  const setSourceMode = useCallback((next: SourceMode) => {
    sourceModeRef.current = next;
    setSourceModeState(next);
  }, []);
  const [stagingPaths, setStagingPaths] = useState<string[]>([]);
  const [activeCardPath, setActiveCardPathState] = useState<string>('');
  const [isMounted, setIsMounted] = useState<boolean>(false);
  const [driveInfo, setDriveInfo] = useState<DriveInfo | null>(null);
  const [localSaveStorage, setLocalSaveStorageState] = useState<LocalSaveStorageInfo | null>(null);
  const localSaveStorageRef = useRef<LocalSaveStorageInfo | null>(null);
  const setLocalSaveStorage = useCallback((next: LocalSaveStorageInfo | null) => {
    localSaveStorageRef.current = next;
    setLocalSaveStorageState(next);
  }, []);
  const [detectedDrives, setDetectedDrives] = useState<DriveInfo[]>([]);
  const [gdriveStatus, setGdriveStatus] = useState<GDriveStatus | null>(null);
  const [files, setFilesState] = useState<CardFile[]>([]);
  const [stats, setStats] = useState<SummaryStats>(EMPTY_STATS);

  const [localCacheCount, setLocalCacheCount] = useState<number>(0);
  const [gdriveCacheCount, setGdriveCacheCount] = useState<number>(0);
  const [localFolderCounts, setLocalFolderCounts] = useState<Record<string, number>>({});
  const [gdriveFolderCounts, setGdriveFolderCounts] = useState<Record<string, number>>({});
  const [matchingStrictness, setMatchingStrictness] = useState<MatchingStrictness>('filename_only');
  const [logs, setLogs] = useState<LogItem[]>([]);
  const [receipts, setReceipts] = useState<VerificationReceipt[]>([]);

  // Background Operation Flags
  const [isScanning, setIsScanningState] = useState<boolean>(false);
  const isScanningRef = useRef<boolean>(false);
  const setIsScanning = useCallback((next: boolean) => {
    isScanningRef.current = next;
    setIsScanningState(next);
  }, []);
  const [isCopying, setIsCopying] = useState<boolean>(false);
  const [isSmartSyncing, setIsSmartSyncing] = useState<boolean>(false);
  const [isUploadingDrive, setIsUploadingDrive] = useState<boolean>(false);
  const [isIndexingCloud, setIsIndexingCloud] = useState<boolean>(false);
  const [isIndexingLocal, setIsIndexingLocal] = useState<boolean>(false);
  const [isDeleting, setIsDeleting] = useState<boolean>(false);
  const [isMockLoading, setIsMockLoading] = useState<boolean>(false);
  const [isCleaningPreviews, setIsCleaningPreviews] = useState<boolean>(false);
  const [isEvictingCache, setIsEvictingCache] = useState<boolean>(false);
  const [previewStats, setPreviewStats] = useState<PreviewStats | null>(null);
  const [activeCopyPaths, setActiveCopyPaths] = useState<string[]>([]);
  const [activeSmartSyncPaths, setActiveSmartSyncPaths] = useState<string[]>([]);
  const [uploadQueue, setUploadQueue] = useState<UploadQueueItem[]>([]);
  const [activeUploadSourcePath, setActiveUploadSourcePath] = useState<string>('');

  // Toast Notices
  const [toasts, setToasts] = useState<ToastMessage[]>([]);
  const toastTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());

  const callbacksRef = useRef(callbacks);
  useEffect(() => {
    callbacksRef.current = callbacks;
  }, [callbacks]);

  const filesRef = useRef<CardFile[]>([]);
  const activeCardRef = useRef<string>('');
  const summaryRequestSeqRef = useRef<number>(0);
  const summaryAbortRef = useRef<AbortController | null>(null);
  const uploadWsSettledSeqRef = useRef<number>(0);
  const authInFlightRef = useRef<boolean>(false);

  const updateActiveCardPath = useCallback((nextPath: string) => {
    const normalized = nextPath || '';
    if (activeCardRef.current !== normalized) {
      activeCardRef.current = normalized;
      filesRef.current = [];
      setFilesState([]);
      setStats(EMPTY_STATS);
      callbacksRef.current?.onCardPathChanged?.(normalized);
    }
    setActiveCardPathState(normalized);
  }, []);

  const updateFiles = useCallback((nextFiles: CardFile[]) => {
    filesRef.current = nextFiles;
    setFilesState(nextFiles);
    callbacksRef.current?.onFilesUpdated?.(nextFiles);
  }, []);

  const dismissToast = useCallback((id: string) => {
    const existing = toastTimersRef.current.get(id);
    if (existing !== undefined) {
      clearTimeout(existing);
      toastTimersRef.current.delete(id);
    }
    setToasts((prev) => prev.filter((t) => t.id !== id));
  }, []);

  const pushToast = useCallback((variant: ToastVariant, title: string, detail?: string) => {
    const id = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    setToasts((prev) => [...prev.slice(-3), { id, variant, title, detail }]);
    const ttl = variant === 'error' ? 7000 : variant === 'warning' ? 5500 : 4000;
    const timer = setTimeout(() => {
      toastTimersRef.current.delete(id);
      setToasts((prev) => prev.filter((t) => t.id !== id));
    }, ttl);
    toastTimersRef.current.set(id, timer);
  }, []);

  const reportError = useCallback(
    (err: unknown, fallbackTitle: string) => {
      if (err instanceof ApiError) {
        if (err.isBusy) {
          pushToast('warning', 'Operation Busy (HTTP 409)', err.message);
        } else {
          pushToast('error', fallbackTitle, err.message);
        }
      } else if (err instanceof Error) {
        pushToast('error', fallbackTitle, err.message);
      } else {
        pushToast('error', fallbackTitle, 'Unexpected network or server error.');
      }
    },
    [pushToast]
  );

  // Isolated External Progress Store keyed by job_id (supports simultaneous multi-source progress cards)
  const progressMapRef = useRef<Record<string, ProgressState>>({});
  const progressSnapshotRef = useRef<ProgressState[]>([]);
  const progressListenersRef = useRef<Set<() => void>>(new Set());
  const progressHideTimersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());

  const syncTransferPathSets = useCallback(() => {
    const copyPaths = new Set<string>();
    const smartPaths = new Set<string>();
    for (const entry of Object.values(progressMapRef.current)) {
      if (!entry || !entry.active || entry.percent >= 100) continue;
      if (entry.type === 'copy' && entry.source_path) copyPaths.add(entry.source_path);
      if (entry.type === 'smart_sync' && entry.source_path) smartPaths.add(entry.source_path);
    }
    setActiveCopyPaths(Array.from(copyPaths));
    setActiveSmartSyncPaths(Array.from(smartPaths));
    setIsCopying(copyPaths.size > 0);
    setIsSmartSyncing(smartPaths.size > 0);
  }, []);

  const emitProgressSnapshot = useCallback(() => {
    const entries = Object.values(progressMapRef.current).filter((e): e is ProgressState => Boolean(e && e.active));
    entries.sort((a, b) => {
      const ia = a.type ? PROGRESS_JOB_ORDER.indexOf(a.type) : 99;
      const ib = b.type ? PROGRESS_JOB_ORDER.indexOf(b.type) : 99;
      if (ia !== ib) return ia - ib;
      return (a.job_id || a.title).localeCompare(b.job_id || b.title);
    });
    progressSnapshotRef.current = entries;
    for (const listener of progressListenersRef.current) {
      listener();
    }
  }, []);

  const clearProgressHideTimer = useCallback((jobKey?: string) => {
    if (jobKey !== undefined) {
      const existing = progressHideTimersRef.current.get(jobKey);
      if (existing !== undefined) {
        clearTimeout(existing);
        progressHideTimersRef.current.delete(jobKey);
      }
      return;
    }
    for (const timer of progressHideTimersRef.current.values()) {
      clearTimeout(timer);
    }
    progressHideTimersRef.current.clear();
  }, []);

  const updateJobProgress = useCallback(
    (
      jobKey: string,
      jobType: ProgressJobType,
      updater: ProgressState | ((prev: ProgressState | undefined) => ProgressState)
    ) => {
      const prev = progressMapRef.current[jobKey];
      const next = typeof updater === 'function' ? updater(prev) : updater;
      if (next.active) {
        progressMapRef.current[jobKey] = { ...next, type: jobType, job_id: next.job_id || jobKey };
      } else {
        delete progressMapRef.current[jobKey];
      }
      emitProgressSnapshot();
      syncTransferPathSets();
    },
    [emitProgressSnapshot, syncTransferPathSets]
  );

  const scheduleProgressHide = useCallback(
    (jobKey: string, delayMs: number) => {
      clearProgressHideTimer(jobKey);
      const timer = setTimeout(() => {
        progressHideTimersRef.current.delete(jobKey);
        if (progressMapRef.current[jobKey]?.active) {
          delete progressMapRef.current[jobKey];
          emitProgressSnapshot();
          syncTransferPathSets();
        }
      }, delayMs);
      progressHideTimersRef.current.set(jobKey, timer);
    },
    [clearProgressHideTimer, emitProgressSnapshot, syncTransferPathSets]
  );

  const handleCancelJob = useCallback(
    async (jobType: ProgressJobType, mode: 'graceful' | 'force' = 'graceful', jobId?: string) => {
      if (jobType !== 'copy' && jobType !== 'upload_drive' && jobType !== 'smart_sync') return;
      const mapKey = jobId || jobType;
      const snapshotBeforeCancel = progressMapRef.current[mapKey];
      updateJobProgress(mapKey, jobType, (prev) => ({
        ...(prev ?? { percent: 0 }),
        active: true,
        cancelling: true,
        stop_mode: mode,
        title:
          mode === 'graceful'
            ? jobType === 'upload_drive'
              ? 'Finishing current upload(s) before stopping...'
              : 'Finishing current file before stopping...'
            : jobType === 'upload_drive'
            ? 'Force stopping Google Drive Upload...'
            : jobType === 'smart_sync'
            ? 'Force stopping Smart Upload...'
            : 'Force stopping Local Copy...',
        type: jobType,
      }));
      try {
        await apiPost<ActionAcceptedResponse>('/api/jobs/cancel', {
          job_type: jobType,
          job_id: jobId,
          mode,
        });
      } catch (err) {
        updateJobProgress(mapKey, jobType, (prev) => {
          if (!prev?.active) return prev ?? { active: false, title: '', percent: 0, type: jobType };
          return {
            ...prev,
            cancelling: false,
            stop_mode: undefined,
            title: snapshotBeforeCancel?.title ?? prev.title,
          };
        });
        reportError(err, 'Failed to Stop Transfer');
      }
    },
    [reportError, updateJobProgress]
  );

  const progressStore = useMemo<ProgressStore>(
    () => ({
      subscribe: (listener: () => void) => {
        progressListenersRef.current.add(listener);
        return () => {
          progressListenersRef.current.delete(listener);
        };
      },
      getSnapshot: () => progressSnapshotRef.current,
      dismiss: (jobKey?: string) => {
        if (jobKey !== undefined) {
          clearProgressHideTimer(jobKey);
          if (progressMapRef.current[jobKey]) {
            delete progressMapRef.current[jobKey];
            emitProgressSnapshot();
            syncTransferPathSets();
          }
          return;
        }
        clearProgressHideTimer();
        progressMapRef.current = {};
        emitProgressSnapshot();
        syncTransferPathSets();
      },
      cancel: (jobType: ProgressJobType, mode: 'graceful' | 'force' = 'graceful', jobId?: string) => {
        void handleCancelJob(jobType, mode, jobId);
      },
    }),
    [clearProgressHideTimer, emitProgressSnapshot, handleCancelJob, syncTransferPathSets]
  );

  useEffect(() => {
    const toastTimers = toastTimersRef.current;
    return () => {
      summaryAbortRef.current?.abort();
      clearProgressHideTimer();
      for (const t of toastTimers.values()) {
        clearTimeout(t);
      }
      toastTimers.clear();
    };
  }, [clearProgressHideTimer]);

  // ---------------- API Fetchers ---------------- //

  const fetchActiveCard = useCallback(async (): Promise<ActiveCardApiResponse | null> => {
    try {
      const data = await apiGet<ActiveCardApiResponse>('/api/active-card');
      updateActiveCardPath(data.card_path || '');
      setIsMounted(Boolean(data.is_mounted));
      setDriveInfo(data.drive_info);
      if (data.source_mode) setSourceMode(data.source_mode);
      if (Array.isArray(data.staging_paths)) setStagingPaths(data.staging_paths);
      return data;
    } catch (err) {
      console.error('Error fetching active card:', err);
      return null;
    }
  }, [setSourceMode, updateActiveCardPath]);

  const fetchDrives = useCallback(async () => {
    try {
      const data = await apiGet<DrivesApiResponse>('/api/drives');
      setDetectedDrives(data.drives || []);
    } catch (err) {
      console.error('Error fetching drives:', err);
    }
  }, []);

  const fetchLocalSaveStorage = useCallback(async (): Promise<LocalSaveStorageInfo | null> => {
    try {
      const data = await apiGet<LocalSaveStorageApiResponse>('/api/local-save-storage');
      const next = data.storage ?? null;
      setLocalSaveStorage(next);
      return next;
    } catch (err) {
      console.error('Error fetching local save storage:', err);
      return localSaveStorageRef.current;
    }
  }, [setLocalSaveStorage]);

  const fetchSettings = useCallback(async () => {
    try {
      const data = await apiGet<SettingsApiResponse>('/api/settings');
      setSettings(data.settings);
      setLocalCacheCount(data.local_cache_count || 0);
      setGdriveCacheCount(data.gdrive_cache_count || 0);
      if (data.local_folder_counts) setLocalFolderCounts(data.local_folder_counts);
      if (data.gdrive_folder_counts) setGdriveFolderCounts(data.gdrive_folder_counts);
      if (Array.isArray(data.settings.staging_paths_list)) {
        setStagingPaths(data.settings.staging_paths_list);
      }
      if (data.settings.matching_strictness) {
        setMatchingStrictness(data.settings.matching_strictness);
      }
    } catch (err) {
      console.error('Error fetching settings:', err);
    }
  }, []);

  const applySummaryPayload = useCallback(
    (sumData: SummaryApiResponse) => {
      if (sumData.cfx_path !== undefined) {
        updateActiveCardPath(sumData.cfx_path || '');
        setIsMounted(Boolean(sumData.cfx_path && sumData.drive_info));
      }
      setStats(sumData.stats);
      setDriveInfo(sumData.drive_info ?? null);
      if (sumData.source_mode) setSourceMode(sumData.source_mode);
      if (Array.isArray(sumData.staging_paths)) setStagingPaths(sumData.staging_paths);
      if (sumData.local_cache_count !== undefined) setLocalCacheCount(sumData.local_cache_count);
      if (sumData.gdrive_cache_count !== undefined) setGdriveCacheCount(sumData.gdrive_cache_count);
      if (sumData.local_folder_counts) setLocalFolderCounts(sumData.local_folder_counts);
      if (sumData.gdrive_folder_counts) setGdriveFolderCounts(sumData.gdrive_folder_counts);
      if (sumData.matching_strictness) setMatchingStrictness(sumData.matching_strictness);
      if (Array.isArray(sumData.upload_queue)) setUploadQueue(sumData.upload_queue);
      if (sumData.local_save_storage !== undefined) {
        setLocalSaveStorage(sumData.local_save_storage ?? null);
      }
      if (sumData.preview_stats !== undefined) {
        setPreviewStats(sumData.preview_stats ?? null);
      }
    },
    [setLocalSaveStorage, setSourceMode, updateActiveCardPath]
  );

  const fetchSummaryAndFiles = useCallback(async () => {
    const reqId = ++summaryRequestSeqRef.current;
    summaryAbortRef.current?.abort();
    const controller = new AbortController();
    summaryAbortRef.current = controller;

    try {
      const [sumData, filesData] = await Promise.all([
        apiGet<SummaryApiResponse>('/api/summary', controller.signal),
        apiGet<FilesApiResponse>('/api/files', controller.signal),
      ]);
      if (reqId !== summaryRequestSeqRef.current || controller.signal.aborted) {
        return;
      }
      applySummaryPayload(sumData);
      const rawFiles = filesData.files || [];
      const targetPath = sumData.cfx_path || '';
      const scopedFiles = targetPath
        ? rawFiles.filter((f) => !f.card_path || sameNormalizedPath(f.card_path, targetPath))
        : [];
      updateFiles(scopedFiles);
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        return;
      }
      console.error('Error fetching summary and files:', err);
    }
  }, [applySummaryPayload, updateFiles]);

  const fetchGDriveStatus = useCallback(async () => {
    try {
      const data = await apiGet<GDriveStatus>('/api/gdrive/status');
      setGdriveStatus(data);
      if (data.cached_files_count !== undefined) setGdriveCacheCount(data.cached_files_count);
      if (data.gdrive_folder_counts) setGdriveFolderCounts(data.gdrive_folder_counts);
    } catch (err) {
      console.error('Error fetching GDrive status:', err);
    }
  }, []);

  const fetchLogs = useCallback(async () => {
    try {
      const data = await apiGet<LogsApiResponse>('/api/logs');
      setLogs(data.logs || []);
    } catch (err) {
      console.error('Error fetching logs:', err);
    }
  }, []);

  const fetchReceipts = useCallback(async () => {
    try {
      const data = await apiGet<ReceiptsApiResponse>('/api/receipts');
      setReceipts(data.receipts || []);
    } catch (err) {
      console.error('Error fetching receipts:', err);
    }
  }, []);

  // Apply progress snapshot or WebSocket event
  const handleSocketEvent = useCallback(
    (msg: BackendSocketEvent) => {
      switch (msg.type) {
        case 'volume_mounted':
        case 'camera_card_detected':
          void fetchDrives();
          void fetchActiveCard();
          void fetchSettings();
          break;

        case 'volume_unmounted':
          void fetchDrives();
          void fetchSettings();
          void fetchSummaryAndFiles();
          break;

        case 'drive_released':
          pushToast('info', 'Drive Released', msg.message || `${msg.mountpoint} is ready to unplug or format.`);
          void fetchDrives();
          void fetchActiveCard();
          void fetchLogs();
          break;

        case 'active_card_updated':
          if (sourceModeRef.current === 'card') {
            updateActiveCardPath(msg.path);
          }
          void fetchDrives();
          void fetchSettings();
          void fetchSummaryAndFiles();
          break;

        case 'scan_started':
          clearProgressHideTimer('scan');
          setIsScanning(true);
          updateJobProgress('scan', 'scan', {
            active: true,
            title: 'Scanning Camera Media...',
            percent: 5,
            type: 'scan',
          });
          break;

        case 'scan_status':
          clearProgressHideTimer('scan');
          setIsScanning(true);
          updateJobProgress('scan', 'scan', (prev) => ({
            ...(prev ?? { percent: 5 }),
            active: true,
            title: msg.message || 'Scanning Camera Media...',
            type: 'scan',
          }));
          break;

        case 'card_scan_progress':
          clearProgressHideTimer('scan');
          updateJobProgress('scan', 'scan', {
            active: true,
            title: 'Evaluating Media & Hashes...',
            current_file: msg.current_file,
            current: msg.current,
            total: msg.total,
            percent: safePercentValue(msg.percent, msg.current, msg.total),
            type: 'scan',
          });
          break;

        case 'hashing_progress':
          clearProgressHideTimer('scan');
          updateJobProgress('scan', 'scan', {
            active: true,
            title: 'Computing Chunked MD5...',
            current_file: msg.current_file,
            current: msg.current,
            total: msg.total,
            percent: safeRatioPercent(msg.current, msg.total, 0),
            detail: msg.message,
            type: 'scan',
          });
          break;

        case 'scan_completed': {
          setIsScanning(false);
          const matchesActive = !msg.card_path || sameNormalizedPath(msg.card_path, activeCardRef.current);
          if (msg.local_cache_count !== undefined) setLocalCacheCount(msg.local_cache_count);
          if (msg.gdrive_cache_count !== undefined) setGdriveCacheCount(msg.gdrive_cache_count);
          if (matchesActive && msg.stats) setStats(msg.stats);
          if (matchesActive && msg.preview_stats !== undefined) setPreviewStats(msg.preview_stats ?? null);
          updateJobProgress('scan', 'scan', {
            active: true,
            title: 'Card Evaluation Complete!',
            percent: 100,
            type: 'scan',
          });
          void fetchSummaryAndFiles();
          void fetchLogs();
          scheduleProgressHide('scan', 2000);
          break;
        }

        case 'scan_error': {
          const localWasActive =
            !isScanningRef.current &&
            Boolean(progressMapRef.current.local_scan?.active) &&
            !progressMapRef.current.scan?.active;
          setIsScanning(false);
          setIsIndexingLocal(false);
          const errorTarget: ProgressJobType = localWasActive ? 'local_scan' : 'scan';
          updateJobProgress(errorTarget, errorTarget, {
            active: true,
            title: localWasActive ? `Local Index Failed: ${msg.error}` : `Scan Failed: ${msg.error}`,
            percent: 100,
            type: errorTarget,
          });
          pushToast('error', localWasActive ? 'Local Index Failed' : 'Card Scan Failed', msg.error);
          void fetchLogs();
          scheduleProgressHide(errorTarget, 4000);
          break;
        }

        case 'local_scan_started':
          clearProgressHideTimer('local_scan');
          setIsIndexingLocal(true);
          updateJobProgress('local_scan', 'local_scan', {
            active: true,
            title: 'Indexing Local Backup Directories...',
            detail: msg.message || 'Walking directory tree...',
            percent: 10,
            type: 'local_scan',
          });
          break;

        case 'local_scan_progress':
          clearProgressHideTimer('local_scan');
          updateJobProgress('local_scan', 'local_scan', {
            active: true,
            title: 'Scanning Local Media Files...',
            current_file: msg.current_file,
            current: msg.current,
            total: msg.total,
            percent: safePercentValue(msg.percent, msg.current, msg.total),
            detail: msg.message || `${msg.current} / ${msg.total} files`,
            type: 'local_scan',
          });
          break;

        case 'local_scan_completed':
          setIsIndexingLocal(false);
          if (msg.local_cache_count !== undefined) setLocalCacheCount(msg.local_cache_count);
          if (msg.gdrive_cache_count !== undefined) setGdriveCacheCount(msg.gdrive_cache_count);
          if (msg.local_folder_counts) setLocalFolderCounts(msg.local_folder_counts);
          if (msg.stats) setStats(msg.stats);
          updateJobProgress('local_scan', 'local_scan', {
            active: true,
            title: `Local Index Complete! (${msg.indexed_count || 0} files indexed)`,
            percent: 100,
            type: 'local_scan',
          });
          void fetchSummaryAndFiles();
          void fetchLogs();
          scheduleProgressHide('local_scan', 2500);
          break;

        case 'cloud_index_started':
          clearProgressHideTimer('cloud_index');
          setIsIndexingCloud(true);
          updateJobProgress('cloud_index', 'cloud_index', {
            active: true,
            title: 'Crawling Google Drive Index...',
            detail: msg.message || 'Connecting to Google Drive API...',
            percent: 10,
            type: 'cloud_index',
          });
          break;

        case 'cloud_index_status':
          clearProgressHideTimer('cloud_index');
          setIsIndexingCloud(true);
          updateJobProgress('cloud_index', 'cloud_index', (prev) => ({
            ...prev,
            active: true,
            title: 'Crawling Google Drive Index...',
            detail: msg.message,
            percent: prev?.type === 'cloud_index' ? Math.max(12, prev.percent) : 12,
            type: 'cloud_index',
          }));
          break;

        case 'cloud_index_progress': {
          clearProgressHideTimer('cloud_index');
          const indexed = Math.max(0, msg.files_indexed || 0);
          updateJobProgress('cloud_index', 'cloud_index', {
            active: true,
            title: 'Indexing Google Drive Media...',
            detail: msg.message || `${indexed} files discovered`,
            percent: Math.min(95, Math.max(20, Math.round((indexed / 200) * 100))),
            type: 'cloud_index',
          });
          break;
        }

        case 'cloud_index_completed':
          setIsIndexingCloud(false);
          if (msg.local_cache_count !== undefined) setLocalCacheCount(msg.local_cache_count);
          if (msg.gdrive_cache_count !== undefined) setGdriveCacheCount(msg.gdrive_cache_count);
          if (msg.gdrive_folder_counts) setGdriveFolderCounts(msg.gdrive_folder_counts);
          if (msg.stats) setStats(msg.stats);
          updateJobProgress('cloud_index', 'cloud_index', {
            active: true,
            title: `Cloud Index Updated (${msg.result?.total_files || 0} media files)`,
            percent: 100,
            type: 'cloud_index',
          });
          void fetchGDriveStatus();
          void fetchSummaryAndFiles();
          void fetchLogs();
          scheduleProgressHide('cloud_index', 2500);
          break;

        case 'cloud_index_error':
          setIsIndexingCloud(false);
          updateJobProgress('cloud_index', 'cloud_index', {
            active: true,
            title: `Cloud Index Error: ${msg.error}`,
            percent: 100,
            type: 'cloud_index',
          });
          pushToast('error', 'Google Drive Index Error', msg.error);
          void fetchLogs();
          scheduleProgressHide('cloud_index', 4000);
          break;

        case 'copy_started': {
          const jid = msg.job_id || (msg.source_path ? `copy:${normKey(msg.source_path)}` : 'copy');
          copyZeroDipByJob.delete(jid);
          clearProgressHideTimer(jid);
          updateJobProgress(jid, 'copy', {
            job_id: jid,
            active: true,
            title: msg.source_label
              ? `Copying ${msg.source_label} → Local`
              : msg.destination
              ? `Offloading to ${msg.destination}`
              : 'Offloading to Local Storage...',
            source_path: msg.source_path,
            source_label: msg.source_label,
            destination: msg.destination,
            percent: 0,
            speed_samples: [],
            cancelling: false,
            stop_mode: undefined,
            type: 'copy',
          });
          break;
        }

        case 'copy_progress': {
          const jid = msg.job_id || (msg.source_path ? `copy:${normKey(msg.source_path)}` : 'copy');
          clearProgressHideTimer(jid);
          updateJobProgress(jid, 'copy', (prev) => {
            const rawSpeed =
              typeof msg.speed_mb_s === 'number' && Number.isFinite(msg.speed_mb_s)
                ? msg.speed_mb_s
                : 0;
            const newSpeed = resolveCopySpeedSample(
              jid,
              prev?.speed_mb_s,
              prev?.copied_bytes,
              rawSpeed,
              msg.copied_bytes,
              msg.current_file
            );
            const pct = safePercentValue(msg.percent, msg.file_index, msg.total_files);
            const updatedSamples = appendPinnedSpeedSample(prev?.speed_samples, pct, newSpeed);
            const dest = msg.destination || prev?.destination;
            const sLabel = msg.source_label || prev?.source_label;

            return {
              job_id: jid,
              active: true,
              title: prev?.cancelling
                ? prev.stop_mode === 'force'
                  ? 'Force stopping Local Copy...'
                  : 'Finishing current file before stopping...'
                : sLabel
                ? `Copying ${sLabel} → Local`
                : dest
                ? `Offloading to ${dest}`
                : 'Offloading to Local Storage...',
              source_path: msg.source_path || prev?.source_path,
              source_label: sLabel,
              current_file: msg.current_file,
              current: msg.file_index,
              total: msg.total_files,
              percent: pct,
              detail: `${msg.file_index} of ${msg.total_files}`,
              speed_mb_s: newSpeed,
              eta_seconds: msg.eta_seconds,
              copied_bytes: msg.copied_bytes,
              total_bytes: msg.total_bytes,
              destination: dest,
              speed_samples: updatedSamples,
              cancelling: prev?.cancelling,
              stop_mode: prev?.stop_mode,
              type: 'copy',
            };
          });
          break;
        }

        case 'copy_completed': {
          const jid = msg.job_id || (msg.source_path ? `copy:${normKey(msg.source_path)}` : 'copy');
          copyZeroDipByJob.delete(jid);
          const matchesActive = !msg.card_path || sameNormalizedPath(msg.card_path, activeCardRef.current);
          if (matchesActive && msg.stats) setStats(msg.stats);
          if (msg.local_cache_count !== undefined) setLocalCacheCount(msg.local_cache_count);
          if (msg.local_folder_counts) setLocalFolderCounts(msg.local_folder_counts);
          if (msg.local_save_storage !== undefined) {
            setLocalSaveStorage(msg.local_save_storage ?? null);
          }
          const wasCancelled = Boolean(msg.cancelled || msg.result?.cancelled);
          const hitDiskFull = Boolean(msg.result?.disk_full);
          const copiedCount = msg.result?.copied_count ?? 0;
          const totalFiles = msg.result?.total_files ?? 0;
          updateJobProgress(jid, 'copy', (prev) => ({
            job_id: jid,
            active: true,
            title: wasCancelled
              ? `Local Copy Stopped (${copiedCount} of ${totalFiles} files)`
              : hitDiskFull
              ? `Destination Full — Copied ${copiedCount} of ${totalFiles} file${totalFiles === 1 ? '' : 's'}`
              : msg.source_label
              ? `Local Offload Complete (${msg.source_label})`
              : 'Local Backup Offload Complete!',
            source_path: msg.source_path || prev?.source_path,
            source_label: msg.source_label || prev?.source_label,
            percent: wasCancelled
              ? (prev?.percent ?? 0)
              : hitDiskFull
              ? (totalFiles > 0 && copiedCount >= totalFiles ? 100 : (prev?.percent ?? 0))
              : 100,
            speed_samples: prev?.speed_samples,
            speed_mb_s: wasCancelled || hitDiskFull ? 0 : prev?.speed_mb_s,
            copied_bytes: wasCancelled || hitDiskFull ? prev?.copied_bytes : (prev?.total_bytes ?? prev?.copied_bytes),
            total_bytes: prev?.total_bytes,
            total: prev?.total,
            current: wasCancelled || hitDiskFull ? copiedCount : prev?.total,
            cancelling: false,
            stop_mode: undefined,
            type: 'copy',
          }));
          if (wasCancelled) {
            pushToast('info', 'Transfer Stopped', `Copied ${copiedCount} of ${totalFiles} file(s) before stopping.`);
          } else if (hitDiskFull) {
            pushToast(
              'warning',
              `Destination Drive Full (${copiedCount} of ${totalFiles} copied)`,
              msg.result?.errors?.[0] || 'Free up space on the destination drive to copy the remaining files.'
            );
          } else if (msg.result?.errors && msg.result.errors.length > 0) {
            pushToast(
              'warning',
              `Copied ${msg.result.copied_count} of ${msg.result.total_files} file(s)`,
              msg.result.errors.slice(0, 2).join(' | ')
            );
          }
          void fetchSummaryAndFiles();
          void fetchDrives();
          void fetchLogs();
          scheduleProgressHide(jid, hitDiskFull ? 4500 : 2500);
          break;
        }

        case 'copy_error': {
          const jid = msg.job_id || (msg.source_path ? `copy:${normKey(msg.source_path)}` : 'copy');
          updateJobProgress(jid, 'copy', {
            job_id: jid,
            active: true,
            source_path: msg.source_path,
            source_label: msg.source_label,
            title: `Copy Error: ${msg.error}`,
            percent: 100,
            type: 'copy',
          });
          pushToast('error', 'Local Copy Failed', msg.error);
          void fetchLogs();
          scheduleProgressHide(jid, 4000);
          break;
        }

        case 'smart_sync_started': {
          const jid = msg.job_id || (msg.source_path ? `smart_sync:${normKey(msg.source_path)}` : 'smart_sync');
          clearProgressHideTimer(jid);
          updateJobProgress(jid, 'smart_sync', {
            job_id: jid,
            active: true,
            title: msg.source_label ? `Smart Upload: ${msg.source_label}` : 'Smart Upload Active...',
            source_path: msg.source_path,
            source_label: msg.source_label,
            destination: msg.destination || 'Local + Google Drive',
            percent: 0,
            speed_samples: [],
            cancelling: false,
            stop_mode: undefined,
            type: 'smart_sync',
          });
          break;
        }

        case 'smart_sync_progress': {
          const jid = msg.job_id || (msg.source_path ? `smart_sync:${normKey(msg.source_path)}` : 'smart_sync');
          clearProgressHideTimer(jid);
          updateJobProgress(jid, 'smart_sync', (prev) => {
            const newSpeed =
              typeof msg.speed_mb_s === 'number' && Number.isFinite(msg.speed_mb_s)
                ? msg.speed_mb_s
                : 0;
            const pct = safePercentValue(msg.percent, msg.file_index, msg.total_files);
            const updatedSamples = appendPinnedSpeedSample(prev?.speed_samples, pct, newSpeed);
            const sLabel = msg.source_label || prev?.source_label;

            return {
              job_id: jid,
              active: true,
              title: prev?.cancelling
                ? prev.stop_mode === 'force'
                  ? 'Force stopping Smart Upload...'
                  : 'Finishing current file before stopping...'
                : sLabel
                ? `Smart Upload: ${sLabel}`
                : 'Smart Upload Active...',
              source_path: msg.source_path || prev?.source_path,
              source_label: sLabel,
              phase: msg.phase,
              current_file: msg.current_file,
              current: msg.uploaded_count ?? msg.file_index,
              total: msg.total_files,
              percent: pct,
              detail: `${msg.copied_count ?? 0} local · ${msg.uploaded_count ?? 0}/${msg.total_files} cloud`,
              speed_mb_s: newSpeed,
              eta_seconds: msg.eta_seconds,
              copied_bytes: msg.copied_bytes,
              uploaded_bytes: msg.uploaded_bytes,
              total_bytes: msg.total_bytes,
              source_freed_bytes: msg.source_freed_bytes,
              previews_freed_bytes: msg.previews_freed_bytes,
              cache_evicted_bytes: msg.cache_evicted_bytes,
              destination: msg.destination || prev?.destination,
              speed_samples: updatedSamples,
              cancelling: prev?.cancelling,
              stop_mode: prev?.stop_mode,
              type: 'smart_sync',
            };
          });
          break;
        }

        case 'smart_sync_completed': {
          const jid = msg.job_id || (msg.source_path ? `smart_sync:${normKey(msg.source_path)}` : 'smart_sync');
          const matchesActive = !msg.card_path || sameNormalizedPath(msg.card_path, activeCardRef.current);
          if (matchesActive && msg.stats) setStats(msg.stats);
          if (matchesActive && msg.drive_info !== undefined) setDriveInfo(msg.drive_info);
          if (matchesActive && msg.preview_stats !== undefined) setPreviewStats(msg.preview_stats ?? null);
          if (msg.local_cache_count !== undefined) setLocalCacheCount(msg.local_cache_count);
          if (msg.gdrive_cache_count !== undefined) setGdriveCacheCount(msg.gdrive_cache_count);
          if (msg.local_folder_counts) setLocalFolderCounts(msg.local_folder_counts);
          if (msg.gdrive_folder_counts) setGdriveFolderCounts(msg.gdrive_folder_counts);
          if (msg.local_save_storage !== undefined) setLocalSaveStorage(msg.local_save_storage ?? null);

          const res = msg.result;
          const wasCancelled = Boolean(msg.cancelled || res?.cancelled);
          const uploadedCount = res?.uploaded_count ?? 0;
          const totalFiles = res?.total_files ?? 0;
          const freedTotal = (res?.source_freed_bytes ?? 0) + (res?.previews_freed_bytes ?? 0);

          updateJobProgress(jid, 'smart_sync', (prev) => ({
            job_id: jid,
            active: true,
            title: wasCancelled
              ? `Smart Upload Stopped (${uploadedCount}/${totalFiles} cloud)`
              : msg.source_label
              ? `Smart Upload Complete (${msg.source_label})`
              : 'Smart Upload Complete!',
            source_path: msg.source_path || prev?.source_path,
            source_label: msg.source_label || prev?.source_label,
            percent: wasCancelled ? (prev?.percent ?? 0) : 100,
            speed_samples: prev?.speed_samples,
            speed_mb_s: wasCancelled ? 0 : prev?.speed_mb_s,
            source_freed_bytes: res?.source_freed_bytes,
            previews_freed_bytes: res?.previews_freed_bytes,
            cache_evicted_bytes: res?.cache_evicted_bytes,
            cancelling: false,
            stop_mode: undefined,
            type: 'smart_sync',
          }));

          if (wasCancelled) {
            pushToast('info', 'Smart Upload Stopped', `${uploadedCount} of ${totalFiles} file(s) uploaded.`);
          } else if (res?.errors && res.errors.length > 0) {
            pushToast('warning', `Smart Upload Finished with Warnings`, res.errors.slice(0, 2).join(' | '));
          } else {
            const freedNote = freedTotal > 0 ? ` Freed ${formatBytes(freedTotal)} from source.` : '';
            pushToast('success', 'Smart Upload Complete', `${uploadedCount} file(s) backed up locally & to Google Drive.${freedNote}`);
          }
          void fetchSummaryAndFiles();
          void fetchDrives();
          void fetchGDriveStatus();
          void fetchLogs();
          scheduleProgressHide(jid, 3000);
          break;
        }

        case 'smart_sync_error': {
          const jid = msg.job_id || (msg.source_path ? `smart_sync:${normKey(msg.source_path)}` : 'smart_sync');
          updateJobProgress(jid, 'smart_sync', {
            job_id: jid,
            active: true,
            source_path: msg.source_path,
            source_label: msg.source_label,
            title: `Smart Upload Error: ${msg.error}`,
            percent: 100,
            type: 'smart_sync',
          });
          pushToast('error', 'Smart Upload Failed', msg.error);
          void fetchLogs();
          scheduleProgressHide(jid, 4000);
          break;
        }

        case 'cache_eviction_progress':
          pushToast(
            'info',
            'Verifying Cloud Backup for Cache Cleanup',
            `Freed ${formatBytes(msg.freed_bytes)} (${msg.evicted_count} files)`
          );
          break;

        case 'cache_eviction_completed':
          if (msg.local_cache_count !== undefined) setLocalCacheCount(msg.local_cache_count);
          if (msg.local_save_storage !== undefined) setLocalSaveStorage(msg.local_save_storage ?? null);
          if (msg.stats) setStats(msg.stats);
          void fetchSummaryAndFiles();
          void fetchLogs();
          break;

        case 'previews_cleaned':
          if (!msg.card_path || sameNormalizedPath(msg.card_path, activeCardRef.current)) {
            if (msg.preview_stats !== undefined) setPreviewStats(msg.preview_stats ?? null);
            if (msg.drive_info !== undefined) setDriveInfo(msg.drive_info);
          }
          void fetchDrives();
          void fetchLogs();
          break;

        case 'gdrive_upload_started':
          clearProgressHideTimer('upload_drive');
          setIsUploadingDrive(true);
          if (msg.source_path !== undefined) setActiveUploadSourcePath(msg.source_path);
          if (Array.isArray(msg.queue)) setUploadQueue(msg.queue);
          updateJobProgress('upload_drive', 'upload_drive', {
            active: true,
            title: msg.source_label
              ? `Uploading ${msg.source_label} to Google Drive...`
              : 'Uploading Missing Files to Google Drive...',
            source_label: msg.source_label,
            source_path: msg.source_path,
            percent: 0,
            speed_samples: [],
            cancelling: false,
            stop_mode: undefined,
            type: 'upload_drive',
          });
          break;

        case 'gdrive_upload_progress':
          clearProgressHideTimer('upload_drive');
          if (msg.source_path !== undefined) setActiveUploadSourcePath(msg.source_path);
          updateJobProgress('upload_drive', 'upload_drive', (prev) => {
            const newSpeed =
              typeof msg.speed_mb_s === 'number' && Number.isFinite(msg.speed_mb_s)
                ? msg.speed_mb_s
                : 0;
            const pct = safePercentValue(msg.percent, msg.file_index, msg.total_files);
            const updatedSamples = appendPinnedSpeedSample(prev?.speed_samples, pct, newSpeed);
            const activeSourceLabel = msg.source_label || prev?.source_label;

            return {
              active: true,
              title: prev?.cancelling
                ? prev.stop_mode === 'force'
                  ? 'Force stopping Google Drive Upload...'
                  : 'Finishing current upload(s) before stopping...'
                : activeSourceLabel
                ? `Uploading ${activeSourceLabel} to Google Drive...`
                : 'Uploading to Google Drive...',
              source_label: activeSourceLabel,
              source_path: msg.source_path || prev?.source_path,
              queue_remaining: msg.queue_remaining,
              current_file: msg.current_file,
              current: msg.file_index,
              total: msg.total_files,
              percent: pct,
              detail: `${msg.file_index} of ${msg.total_files}`,
              speed_mb_s: newSpeed,
              eta_seconds: msg.eta_seconds,
              uploaded_bytes: msg.uploaded_bytes,
              total_bytes: msg.total_bytes,
              destination: msg.destination || 'Google Drive',
              speed_samples: updatedSamples,
              file_list: msg.file_list || prev?.file_list,
              active_files: msg.active_files || [],
              completed_files: msg.completed_files || [],
              file_percents: msg.file_percents || prev?.file_percents || {},
              cancelling: prev?.cancelling,
              stop_mode: prev?.stop_mode,
              type: 'upload_drive',
            };
          });
          break;

        case 'gdrive_upload_queue_updated':
          setUploadQueue(Array.isArray(msg.queue) ? msg.queue : []);
          break;

        case 'gdrive_upload_completed': {
          uploadWsSettledSeqRef.current += 1;
          setIsUploadingDrive(false);
          setActiveUploadSourcePath('');
          setUploadQueue(Array.isArray(msg.upload_queue) ? msg.upload_queue : []);
          const matchesActive = !msg.card_path || sameNormalizedPath(msg.card_path, activeCardRef.current);
          if (matchesActive && msg.stats) setStats(msg.stats);
          if (matchesActive && msg.drive_info !== undefined) setDriveInfo(msg.drive_info);
          if (msg.gdrive_cache_count !== undefined) setGdriveCacheCount(msg.gdrive_cache_count);
          if (msg.gdrive_folder_counts) setGdriveFolderCounts(msg.gdrive_folder_counts);
          const wasCancelled = Boolean(msg.cancelled || msg.result?.cancelled);
          const uploadedCount = msg.result?.uploaded_count ?? 0;
          const totalFiles = msg.result?.total_files ?? 0;
          const foldersCompleted = msg.result?.folders_completed ?? 1;
          updateJobProgress('upload_drive', 'upload_drive', (prev) => ({
            active: true,
            title: wasCancelled
              ? `Upload Stopped (${uploadedCount} of ${totalFiles} files)`
              : foldersCompleted > 1
              ? `All ${foldersCompleted} Folders Uploaded! (${uploadedCount} files)`
              : `Google Drive Upload Complete! (${uploadedCount} files)`,
            percent: wasCancelled ? (prev?.percent ?? 0) : 100,
            speed_samples: prev?.speed_samples,
            speed_mb_s: wasCancelled ? 0 : prev?.speed_mb_s,
            uploaded_bytes: wasCancelled ? prev?.uploaded_bytes : (prev?.total_bytes ?? prev?.uploaded_bytes),
            total_bytes: prev?.total_bytes,
            total: prev?.total,
            current: wasCancelled ? uploadedCount : prev?.total,
            file_list: prev?.file_list,
            completed_files: wasCancelled ? prev?.completed_files : (prev?.file_list ?? prev?.completed_files),
            cancelling: false,
            stop_mode: undefined,
            type: 'upload_drive',
          }));
          if (wasCancelled) {
            pushToast('info', 'Transfer Stopped', `Uploaded ${uploadedCount} of ${totalFiles} file(s) before stopping.`);
          } else if (msg.result?.errors && msg.result.errors.length > 0) {
            pushToast(
              'warning',
              `Uploaded ${msg.result.uploaded_count} of ${msg.result.total_files} file(s)`,
              msg.result.errors.slice(0, 2).join(' | ')
            );
          } else if (foldersCompleted > 1) {
            pushToast(
              'success',
              'Overnight Upload Complete',
              `Finished ${foldersCompleted} folders (${uploadedCount} files) to Google Drive.`
            );
          }
          void fetchSummaryAndFiles();
          void fetchGDriveStatus();
          void fetchLogs();
          scheduleProgressHide('upload_drive', 2500);
          break;
        }

        case 'gdrive_upload_error':
          uploadWsSettledSeqRef.current += 1;
          setIsUploadingDrive(false);
          setActiveUploadSourcePath('');
          setUploadQueue([]);
          updateJobProgress('upload_drive', 'upload_drive', {
            active: true,
            title: `Google Drive Upload Error: ${msg.error}`,
            percent: 100,
            type: 'upload_drive',
          });
          pushToast('error', 'Google Drive Upload Failed', msg.error);
          void fetchLogs();
          scheduleProgressHide('upload_drive', 4000);
          break;

        case 'delete_started': {
          const sourceTarget = sourceModeRef.current === 'staging' ? 'Local Folder' : 'External Card';
          clearProgressHideTimer('delete');
          setIsDeleting(true);
          updateJobProgress('delete', 'delete', {
            active: true,
            title: `Deleting Backed-Up Files from ${sourceTarget}...`,
            percent: 5,
            total: msg.total_files,
            type: 'delete',
          });
          break;
        }

        case 'delete_progress': {
          const sourceTarget = sourceModeRef.current === 'staging' ? 'Local Folder' : 'External Card';
          clearProgressHideTimer('delete');
          updateJobProgress('delete', 'delete', {
            active: true,
            title: `Deleting Backed-Up Files from ${sourceTarget}...`,
            current_file: msg.current_file,
            current: msg.file_index,
            total: msg.total_files,
            percent: safePercentValue(msg.percent, msg.file_index, msg.total_files),
            freed_bytes: msg.freed_bytes,
            detail: `${msg.file_index} of ${msg.total_files}`,
            type: 'delete',
          });
          break;
        }

        case 'files_deleted_from_card': {
          const isLocalSource = sourceModeRef.current === 'staging';
          const sourceTargetTitle = isLocalSource ? 'Local Folder' : 'External Card';
          const sourceTargetLower = isLocalSource ? 'local folder' : 'external card';
          setIsDeleting(false);
          callbacksRef.current?.onDeleteJobSettled?.();
          const matchesActive = !msg.card_path || sameNormalizedPath(msg.card_path, activeCardRef.current);
          if (matchesActive && msg.stats) setStats(msg.stats);
          if (matchesActive && msg.drive_info !== undefined) setDriveInfo(msg.drive_info);
          if (matchesActive && msg.preview_stats !== undefined) setPreviewStats(msg.preview_stats ?? null);

          const deletedCount = msg.result?.deleted_count ?? 0;
          const freedBytes = msg.result?.freed_bytes ?? 0;
          const prevFreed = msg.result?.previews_freed_bytes ?? 0;
          const errs = msg.result?.errors ?? [];

          updateJobProgress('delete', 'delete', {
            active: true,
            title:
              msg.status === 'error'
                ? `${sourceTargetTitle} Deletion Blocked by Safety Verification`
                : `Deletion Complete! (${deletedCount} file${deletedCount === 1 ? '' : 's'} freed)`,
            percent: 100,
            freed_bytes: freedBytes + prevFreed,
            type: 'delete',
          });

          if (msg.status === 'completed') {
            const extraPrev = prevFreed > 0 ? ` (+${formatBytes(prevFreed)} previews)` : '';
            pushToast(
              'success',
              `Deleted ${deletedCount} Backed-Up File${deletedCount === 1 ? '' : 's'}`,
              `Freed ${formatBytes(freedBytes)}${extraPrev} from ${sourceTargetLower}.`
            );
          } else if (msg.status === 'partial_error') {
            pushToast(
              'warning',
              `Deleted ${deletedCount} File(s) with Warnings`,
              errs.slice(0, 2).join(' | ')
            );
          } else {
            pushToast(
              'error',
              `No Files Deleted from ${sourceTargetTitle}`,
              errs.slice(0, 2).join(' | ') || 'Live backup verification blocked deletion.'
            );
          }

          void fetchSummaryAndFiles();
          void fetchDrives();
          void fetchLogs();
          scheduleProgressHide('delete', 3000);
          break;
        }

        case 'delete_error':
          setIsDeleting(false);
          callbacksRef.current?.onDeleteJobSettled?.();
          updateJobProgress('delete', 'delete', {
            active: true,
            title: `Deletion Failed: ${msg.error}`,
            percent: 100,
            type: 'delete',
          });
          pushToast('error', 'Card Deletion Failed', msg.error);
          void fetchLogs();
          scheduleProgressHide('delete', 4000);
          break;

        case 'file_status_updated': {
          if (!msg.file.card_path || !sameNormalizedPath(msg.file.card_path, activeCardRef.current)) {
            break;
          }
          const prevFiles = filesRef.current;
          if (prevFiles.length === 0) break;
          let changed = false;
          const targetRel = msg.file.rel_path.toLowerCase();
          const nextFiles = prevFiles.map((f) => {
            const sameRel = f.rel_path.toLowerCase() === targetRel;
            const sameId =
              msg.file.id !== undefined && f.id !== undefined && f.id === msg.file.id && sameRel;
            if (!sameId && !sameRel) return f;
            changed = true;
            return { ...f, ...msg.file };
          });
          if (changed) {
            updateFiles(nextFiles);
            setStats(computeStatsFromFiles(nextFiles));
          }
          break;
        }

        default: {
          const _exhaustive: never = msg;
          return _exhaustive;
        }
      }
    },
    [
      clearProgressHideTimer,
      fetchActiveCard,
      fetchDrives,
      fetchGDriveStatus,
      fetchLogs,
      fetchSettings,
      fetchSummaryAndFiles,
      pushToast,
      scheduleProgressHide,
      setIsScanning,
      setLocalSaveStorage,
      updateActiveCardPath,
      updateFiles,
      updateJobProgress,
    ]
  );

  const wasDeletingRef = useRef<boolean>(false);
  useEffect(() => {
    wasDeletingRef.current = isDeleting;
  }, [isDeleting]);

  // Reconnect & Initial Status Recovery (F5): syncs `/api/status` and `/api/summary` + `/api/files`
  const applyActiveJobRecovery = useCallback(
    (activeJobsInput?: ActiveJobStatus[], fallbackJob?: ActiveJobStatus) => {
      const activeJobs =
        activeJobsInput && activeJobsInput.length > 0
          ? activeJobsInput.filter((j) => j.active && j.type)
          : fallbackJob?.active && fallbackJob.type
          ? [fallbackJob]
          : [];

      const activeTypes = new Set(activeJobs.map((j) => j.type).filter(Boolean));
      const activeJobIds = new Set(activeJobs.map((j) => j.job_id || j.type).filter(Boolean));
      const wasDeleting = wasDeletingRef.current;
      const isNowDeleting = activeTypes.has('delete');
      wasDeletingRef.current = isNowDeleting;

      setIsScanning(activeTypes.has('scan'));
      setIsIndexingLocal(activeTypes.has('local_scan'));
      setIsIndexingCloud(activeTypes.has('cloud_index'));
      const copyPaths = activeJobs
        .filter((j) => j.type === 'copy' && j.target_path)
        .map((j) => j.target_path as string);
      const smartPaths = activeJobs
        .filter((j) => j.type === 'smart_sync' && j.target_path)
        .map((j) => j.target_path as string);
      setActiveCopyPaths(copyPaths);
      setActiveSmartSyncPaths(smartPaths);
      setIsCopying(activeTypes.has('copy') || copyPaths.length > 0);
      setIsSmartSyncing(activeTypes.has('smart_sync') || smartPaths.length > 0);
      const isNowUploading = activeTypes.has('upload_drive');
      setIsUploadingDrive(isNowUploading);
      if (!isNowUploading) {
        uploadWsSettledSeqRef.current += 1;
        setActiveUploadSourcePath('');
      }
      setIsDeleting(isNowDeleting);

      if (wasDeleting && !isNowDeleting) {
        callbacksRef.current?.onDeleteJobSettled?.();
      }

      // Clear unfinished or orphaned progress cards for jobs that are no longer active
      let removedAny = false;
      for (const [jKey, existing] of Object.entries(progressMapRef.current)) {
        if (!existing) continue;
        const stillRunning = activeJobIds.has(jKey) || (existing.type ? activeJobIds.has(existing.type) : false);
        if (!stillRunning && existing.active && !progressHideTimersRef.current.has(jKey)) {
          if (existing.percent < 100) {
            delete progressMapRef.current[jKey];
            removedAny = true;
          } else {
            scheduleProgressHide(jKey, 1500);
          }
        }
      }
      if (removedAny) {
        emitProgressSnapshot();
      }

      for (const job of activeJobs) {
        if (!job.type || job.type === 'mock_generate') continue;
        const jobKey = job.job_id || job.type;
        clearProgressHideTimer(jobKey);
        if (job.last_progress) {
          handleSocketEvent(job.last_progress);
        } else {
          const jobType = job.type;
          if (jobType === 'upload_drive' && job.target_path) {
            setActiveUploadSourcePath((prev) => prev || job.target_path || '');
          }
          updateJobProgress(jobKey, jobType, (prev) => ({
            ...prev,
            job_id: jobKey,
            active: true,
            source_path: job.target_path || prev?.source_path,
            source_label: job.source_label || prev?.source_label,
            title: job.description || 'Operation in progress...',
            percent: prev?.active ? prev.percent : 15,
            type: jobType,
          }));
        }
      }
    },
    [clearProgressHideTimer, emitProgressSnapshot, handleSocketEvent, scheduleProgressHide, setIsScanning, updateJobProgress]
  );

  const recoverBackendState = useCallback(async () => {
    const reqId = ++summaryRequestSeqRef.current;
    summaryAbortRef.current?.abort();
    const controller = new AbortController();
    summaryAbortRef.current = controller;

    const [statusSettled, summarySettled, filesSettled] = await Promise.allSettled([
      apiGet<StatusApiResponse>('/api/status', controller.signal),
      apiGet<SummaryApiResponse>('/api/summary', controller.signal),
      apiGet<FilesApiResponse>('/api/files', controller.signal),
    ]);

    if (reqId !== summaryRequestSeqRef.current || controller.signal.aborted) {
      return;
    }

    if (summarySettled.status === 'fulfilled') {
      applySummaryPayload(summarySettled.value);
    }
    if (filesSettled.status === 'fulfilled') {
      const rawFiles = filesSettled.value.files || [];
      const targetPath =
        summarySettled.status === 'fulfilled'
          ? summarySettled.value.cfx_path || ''
          : activeCardRef.current;
      const scopedFiles = targetPath
        ? rawFiles.filter((f) => !f.card_path || sameNormalizedPath(f.card_path, targetPath))
        : [];
      updateFiles(scopedFiles);
    }
    if (statusSettled.status === 'fulfilled') {
      applyActiveJobRecovery(statusSettled.value.active_jobs, statusSettled.value.active_job);
      if (Array.isArray(statusSettled.value.upload_queue)) {
        setUploadQueue(statusSettled.value.upload_queue);
      }
    } else if (summarySettled.status === 'fulfilled') {
      applyActiveJobRecovery(summarySettled.value.active_jobs, summarySettled.value.active_job);
    }
  }, [applyActiveJobRecovery, applySummaryPayload, updateFiles]);

  // Connect WebSocket with reconnect recovery
  useBackendSocket({
    onMessage: handleSocketEvent,
    onOpen: () => {
      void recoverBackendState();
    },
  });

  // Initial Load (fetches initial logs count on load so badge is accurate before opening drawer)
  useEffect(() => {
    let cancelled = false;
    const bootstrap = async () => {
      const [activeRes, drivesRes, settingsRes, gdriveRes, logsRes] = await Promise.allSettled([
        apiGet<ActiveCardApiResponse>('/api/active-card'),
        apiGet<DrivesApiResponse>('/api/drives'),
        apiGet<SettingsApiResponse>('/api/settings'),
        apiGet<GDriveStatus>('/api/gdrive/status'),
        apiGet<LogsApiResponse>('/api/logs'),
      ]);
      if (cancelled) return;

      if (activeRes.status === 'fulfilled' && summaryRequestSeqRef.current === 0) {
        updateActiveCardPath(activeRes.value.card_path || '');
        setIsMounted(Boolean(activeRes.value.is_mounted));
        setDriveInfo(activeRes.value.drive_info);
        if (activeRes.value.source_mode) setSourceMode(activeRes.value.source_mode);
        if (Array.isArray(activeRes.value.staging_paths)) setStagingPaths(activeRes.value.staging_paths);
      }
      if (drivesRes.status === 'fulfilled') {
        setDetectedDrives(drivesRes.value.drives || []);
      }
      if (settingsRes.status === 'fulfilled') {
        const sData = settingsRes.value;
        setSettings(sData.settings);
        setLocalCacheCount(sData.local_cache_count || 0);
        setGdriveCacheCount(sData.gdrive_cache_count || 0);
        if (sData.local_folder_counts) setLocalFolderCounts(sData.local_folder_counts);
        if (sData.gdrive_folder_counts) setGdriveFolderCounts(sData.gdrive_folder_counts);
        if (Array.isArray(sData.settings.staging_paths_list)) {
          setStagingPaths(sData.settings.staging_paths_list);
        }
        if (sData.settings.matching_strictness) {
          setMatchingStrictness(sData.settings.matching_strictness);
        }
      }
      if (gdriveRes.status === 'fulfilled') {
        setGdriveStatus(gdriveRes.value);
        if (gdriveRes.value.cached_files_count !== undefined) {
          setGdriveCacheCount(gdriveRes.value.cached_files_count);
        }
        if (gdriveRes.value.gdrive_folder_counts) {
          setGdriveFolderCounts(gdriveRes.value.gdrive_folder_counts);
        }
      }
      if (logsRes.status === 'fulfilled') {
        setLogs(logsRes.value.logs || []);
      }
    };

    void bootstrap();
    return () => {
      cancelled = true;
    };
  }, [setSourceMode, updateActiveCardPath]);

  // Safety Watchdog for active background job flags
  const isBackgroundJobActive =
    isScanning ||
    isCopying ||
    isSmartSyncing ||
    isUploadingDrive ||
    isIndexingCloud ||
    isIndexingLocal ||
    isDeleting;

  useEffect(() => {
    if (!isBackgroundJobActive) return;
    const timer = setInterval(async () => {
      try {
        const statusData = await apiGet<StatusApiResponse>('/api/status');
        const serverJobs =
          statusData.active_jobs && statusData.active_jobs.length > 0
            ? statusData.active_jobs
            : statusData.active_job?.active
            ? [statusData.active_job]
            : [];
        const serverTypes = new Set(serverJobs.map((j) => j.type).filter(Boolean));
        const anyFinished =
          (isScanning && !serverTypes.has('scan')) ||
          (isCopying && !serverTypes.has('copy')) ||
          (isSmartSyncing && !serverTypes.has('smart_sync')) ||
          (isUploadingDrive && !serverTypes.has('upload_drive')) ||
          (isIndexingCloud && !serverTypes.has('cloud_index')) ||
          (isIndexingLocal && !serverTypes.has('local_scan')) ||
          (isDeleting && !serverTypes.has('delete'));

        if (!statusData.busy || anyFinished) {
          applyActiveJobRecovery(statusData.active_jobs, statusData.active_job);
          void fetchSummaryAndFiles();
        }
      } catch {
        // Leave recovery to next WS reconnect
      }
    }, 25000);
    return () => clearInterval(timer);
  }, [
    applyActiveJobRecovery,
    fetchSummaryAndFiles,
    isBackgroundJobActive,
    isCopying,
    isDeleting,
    isIndexingCloud,
    isIndexingLocal,
    isScanning,
    isSmartSyncing,
    isUploadingDrive,
  ]);

  // ---------------- User Actions ---------------- //

  const handleScanCard = useCallback(
    async (options?: { modeOverride?: MatchingStrictness; cardPathOverride?: string }) => {
      const targetCard = options?.cardPathOverride ?? activeCardPath;
      if (!targetCard) {
        pushToast('warning', 'No Card Selected', 'Select or insert a CFexpress card before scanning.');
        return;
      }

      const effectiveMode = options?.modeOverride ?? matchingStrictness;
      const stage2Integrity =
        effectiveMode === 'md5' ||
        String(settings.stage2_integrity_enabled || 'false').toLowerCase() === 'true';

      let scanAccepted = false;
      setIsScanning(true);
      try {
        await apiPost<ActionAcceptedResponse>('/api/scan', {
          card_path: targetCard,
          matching_mode: effectiveMode,
          stage2_integrity: stage2Integrity,
        });
        scanAccepted = true;
      } catch (err) {
        reportError(err, 'Failed to Start Card Scan');
      } finally {
        if (!scanAccepted) {
          setIsScanning(false);
        }
      }
    },
    [activeCardPath, matchingStrictness, pushToast, reportError, setIsScanning, settings.stage2_integrity_enabled]
  );

  const handleCopyNewToLocal = useCallback(
    async ({
      overrideFiles,
      selectedCount,
      selectedMissingLocalFiles,
      onClearSelection,
      allowAnySource,
      cardPathOverride,
    }: CopyActionOptions) => {
      const targetCard = cardPathOverride || activeCardRef.current;
      let filesToSend: string[] | null = null;

      if (overrideFiles !== undefined) {
        const missingOverrides = overrideFiles.filter((relPath) => {
          const matched = files.find((f) => f.rel_path === relPath);
          return matched ? needsLocalCopy(matched) : true;
        });
        if (missingOverrides.length === 0) {
          pushToast('info', 'Already Backed Up Locally', 'This file already exists in your Local Backup Storage.');
          return;
        }
        filesToSend = missingOverrides;
      } else if (!cardPathOverride && selectedCount > 0) {
        // F1: NEVER send `files: []` when selected files do not need copying
        if (selectedMissingLocalFiles.length === 0) {
          pushToast(
            'info',
            'Nothing to Copy Locally',
            'All selected files are already backed up in your Local Backup Storage.'
          );
          return;
        }
        filesToSend = selectedMissingLocalFiles.map((f) => f.rel_path);
      } else if (!cardPathOverride) {
        const hasUnbackedLocal = files.some(needsLocalCopy);
        if (!hasUnbackedLocal) {
          pushToast(
            'info',
            'All Files Backed Up Locally',
            'Every media file on this source is already backed up locally.'
          );
          return;
        }
        filesToSend = null;
      }

      let copyAccepted = false;
      setIsCopying(true);
      try {
        await apiPost<ActionAcceptedResponse>('/api/actions/copy-to-local', {
          files: filesToSend,
          card_path: targetCard || undefined,
          allow_any_source: Boolean(allowAnySource || cardPathOverride),
        });
        copyAccepted = true;
        if (!overrideFiles && !cardPathOverride) {
          onClearSelection();
        }
      } catch (err) {
        reportError(err, 'Failed to Start Local Copy');
      } finally {
        if (!copyAccepted) {
          syncTransferPathSets();
        }
      }
    },
    [files, pushToast, reportError, syncTransferPathSets]
  );

  const handleSmartUpload = useCallback(
    async ({
      cardPath,
      cardPaths,
      files: overrideFiles,
      deleteSourceMode,
      localCacheMode,
      localCacheMinFreeGb,
      cleanLowresPreviews,
      onClearSelection,
    }: SmartUploadActionOptions = {}) => {
      if (!gdriveStatus?.authenticated) {
        pushToast(
          'warning',
          'Google Drive Not Connected',
          'Connect Google Drive in Settings before starting Smart Upload.'
        );
        return;
      }
      const resolvedCardPaths = cardPaths && cardPaths.length > 0 ? cardPaths : undefined;
      const resolvedCardPath = resolvedCardPaths ? undefined : cardPath || activeCardRef.current || undefined;

      setIsSmartSyncing(true);
      let accepted = false;
      try {
        const res = await apiPost<SmartUploadResponse>('/api/actions/smart-upload', {
          card_path: resolvedCardPath,
          card_paths: resolvedCardPaths,
          files: overrideFiles ?? null,
          delete_source_mode: deleteSourceMode,
          local_cache_mode: localCacheMode,
          local_cache_min_free_gb: localCacheMinFreeGb,
          clean_lowres_previews: cleanLowresPreviews,
        });
        accepted = (res.started_jobs?.length || 0) > 0;
        if (accepted) {
          onClearSelection?.();
          const count = res.started_jobs.length;
          pushToast(
            'info',
            'Smart Upload Started',
            count > 1
              ? `Downloading ${count} sources concurrently and pipelining to Google Drive.`
              : res.message || 'Downloading locally and pipelining to Google Drive.'
          );
        } else {
          pushToast('warning', 'Smart Upload Skipped', res.message || 'No valid sources to sync.');
        }
      } catch (err) {
        reportError(err, 'Failed to Start Smart Upload');
      } finally {
        if (!accepted) {
          syncTransferPathSets();
        }
      }
    },
    [gdriveStatus?.authenticated, pushToast, reportError, syncTransferPathSets]
  );

  const handleUploadToGDrive = useCallback(
    async ({
      overrideFiles,
      selectedCount,
      selectedMissingCloudFiles,
      onClearSelection,
      onRequireSettings,
    }: UploadActionOptions) => {
      if (!gdriveStatus?.authenticated) {
        onRequireSettings();
        pushToast(
          'warning',
          'Google Drive Not Connected',
          'Click "Authorize Google Drive" in Settings to connect your account.'
        );
        return;
      }

      let filesToUpload: string[] | null = null;
      if (overrideFiles !== undefined) {
        const missingOverrides = overrideFiles.filter((relPath) => {
          const matched = files.find((f) => f.rel_path === relPath);
          return matched ? needsCloudUpload(matched) : true;
        });
        if (missingOverrides.length === 0) {
          pushToast('info', 'Already in Google Drive', 'This file is already backed up to Google Drive.');
          return;
        }
        filesToUpload = missingOverrides;
      } else if (selectedCount > 0) {
        if (selectedMissingCloudFiles.length === 0) {
          pushToast(
            'info',
            'Nothing to Upload',
            'All selected files are already backed up to Google Drive.'
          );
          return;
        }
        filesToUpload = selectedMissingCloudFiles.map((f) => f.rel_path);
      } else {
        const hasUnbackedCloud = files.some(needsCloudUpload);
        if (!hasUnbackedCloud) {
          pushToast(
            'info',
            'All Files in Google Drive',
            'Every media file on this CFexpress card is already backed up to Google Drive.'
          );
          return;
        }
        filesToUpload = null;
      }

      let uploadAccepted = false;
      const wasAlreadyUploading = isUploadingDrive;
      const startSettledSeq = uploadWsSettledSeqRef.current;
      if (!wasAlreadyUploading) {
        setIsUploadingDrive(true);
      }
      try {
        const res = await apiPost<UploadQueueActionResponse>('/api/actions/upload-queue', {
          card_path: activeCardRef.current || undefined,
          files: filesToUpload,
        });
        uploadAccepted = true;
        setUploadQueue(res.queue || []);
        if (res.started && uploadWsSettledSeqRef.current === startSettledSeq) {
          setIsUploadingDrive(true);
          if (activeCardRef.current) setActiveUploadSourcePath(activeCardRef.current);
        } else if (res.queued) {
          pushToast('info', 'Added to Upload Queue', res.message);
        } else if (res.already_queued) {
          pushToast('info', 'Already in Upload Queue', res.message);
        }
        if (!overrideFiles) {
          onClearSelection();
        }
      } catch (err) {
        reportError(err, 'Failed to Start Google Drive Upload');
      } finally {
        if (!uploadAccepted && !wasAlreadyUploading) {
          setIsUploadingDrive(false);
        }
      }
    },
    [files, gdriveStatus?.authenticated, isUploadingDrive, pushToast, reportError]
  );

  const handleRemoveQueuedUpload = useCallback(
    async (itemId: string) => {
      try {
        const res = await apiDelete<{ success: boolean; queue: UploadQueueItem[] }>(
          `/api/actions/upload-queue/${encodeURIComponent(itemId)}`
        );
        setUploadQueue(res.queue || []);
      } catch (err) {
        reportError(err, 'Could Not Remove Queued Folder');
      }
    },
    [reportError]
  );

  const handleClearUploadQueue = useCallback(async () => {
    try {
      await apiPost<{ success: boolean; queue: UploadQueueItem[] }>('/api/actions/upload-queue/clear');
      setUploadQueue([]);
    } catch (err) {
      reportError(err, 'Could Not Clear Upload Queue');
    }
  }, [reportError]);

  const handleConfirmDeleteFromCard = useCallback(
    async (
      snapshot: FrozenDeleteSnapshot,
      allowCloudOnly: boolean,
      onClearSelection: () => void
    ) => {
      if (snapshot.files.length === 0) return;

      if (
        !sameNormalizedPath(snapshot.cardPath, activeCardRef.current) ||
        snapshot.sourceMode !== sourceModeRef.current
      ) {
        const label = snapshot.sourceMode === 'staging' ? 'Source Folder' : 'External Card';
        pushToast(
          'error',
          `Active ${label} Changed`,
          `The active ${label.toLowerCase()} changed since opening confirmation. Please review and try again.`
        );
        callbacksRef.current?.onDeleteJobSettled?.();
        return;
      }

      const targetRelPaths = snapshot.files.map((f) => f.rel_path);
      let deleteAccepted = false;
      setIsDeleting(true);
      try {
        await apiPost<ActionAcceptedResponse>('/api/actions/delete-from-card', {
          files: targetRelPaths,
          allow_cloud_only: allowCloudOnly,
          card_path: snapshot.cardPath,
          source_mode: snapshot.sourceMode,
        });
        deleteAccepted = true;
        onClearSelection();
      } catch (err) {
        reportError(
          err,
          snapshot.sourceMode === 'staging' ? 'Failed to Start Folder Deletion' : 'Failed to Start Card Deletion'
        );
      } finally {
        if (!deleteAccepted) {
          setIsDeleting(false);
        }
      }
    },
    [pushToast, reportError]
  );

  const handleOpenLocal = useCallback(
    async (localPath?: string | null) => {
      if (!localPath) return;
      try {
        await apiPost<ActionAcceptedResponse>('/api/actions/open-local', {
          path: localPath,
        });
      } catch (err) {
        reportError(err, 'Could Not Open File in Explorer');
      }
    },
    [reportError]
  );

  const handleConnectGDrive = useCallback(async () => {
    if (authInFlightRef.current) return;
    authInFlightRef.current = true;
    try {
      const data = await apiPost<GDriveAuthResponse>('/api/gdrive/auth');
      if (data.success) {
        await fetchGDriveStatus();
        pushToast('success', 'Google Drive Connected', data.message || 'OAuth authorization succeeded.');
      } else {
        pushToast(
          'error',
          'Google Drive Auth Failed',
          data.detail || data.error || 'Authentication did not succeed.'
        );
      }
    } catch (err) {
      reportError(err, 'Google Drive Auth Failed');
    } finally {
      authInFlightRef.current = false;
    }
  }, [fetchGDriveStatus, pushToast, reportError]);

  const handleDisconnectGDrive = useCallback(async () => {
    if (authInFlightRef.current) return;
    authInFlightRef.current = true;
    try {
      await apiPost<ActionAcceptedResponse>('/api/gdrive/revoke');
      await fetchGDriveStatus();
      pushToast('info', 'Google Drive Disconnected', 'Local OAuth token removed.');
    } catch (err) {
      reportError(err, 'Failed to Disconnect Google Drive');
    } finally {
      authInFlightRef.current = false;
    }
  }, [fetchGDriveStatus, pushToast, reportError]);

  const handleRefreshCloudIndex = useCallback(
    async (onRequireSettings: () => void) => {
      if (!gdriveStatus?.authenticated) {
        onRequireSettings();
        if (gdriveStatus?.credentials_configured) {
          await handleConnectGDrive();
        } else {
          pushToast(
            'warning',
            'Google Drive Not Configured',
            'Place credentials.json in backend/ and authorize in Settings.'
          );
        }
        return;
      }

      let indexAccepted = false;
      setIsIndexingCloud(true);
      try {
        await apiPost<ActionAcceptedResponse>('/api/gdrive/refresh-index');
        indexAccepted = true;
      } catch (err) {
        reportError(err, 'Could Not Start Cloud Indexing');
      } finally {
        if (!indexAccepted) {
          setIsIndexingCloud(false);
        }
      }
    },
    [gdriveStatus?.authenticated, gdriveStatus?.credentials_configured, handleConnectGDrive, pushToast, reportError]
  );

  const handleScanLocalBackup = useCallback(async () => {
    let localAccepted = false;
    setIsIndexingLocal(true);
    try {
      await apiPost<ActionAcceptedResponse>('/api/scan-local');
      localAccepted = true;
    } catch (err) {
      reportError(err, 'Could Not Index Local Backup');
    } finally {
      if (!localAccepted) {
        setIsIndexingLocal(false);
      }
    }
  }, [reportError]);

  const handleGenerateMock = useCallback(async () => {
    setIsMockLoading(true);
    try {
      const data = await apiPost<MockGenerateResponse>('/api/mock/generate');
      if (data.success) {
        const [, activeCardData] = await Promise.all([
          fetchSettings(),
          fetchActiveCard(),
          fetchDrives(),
        ]);
        const freshCardPath = data.cfx_path || activeCardData?.card_path || '';
        if (freshCardPath) {
          await handleScanCard({ cardPathOverride: freshCardPath });
        }
        pushToast(
          'success',
          'Demo CFexpress Card Loaded',
          `Created ${data.files_created} sample camera files.`
        );
      }
    } catch (err) {
      reportError(err, 'Failed to Generate Demo Card');
    } finally {
      setIsMockLoading(false);
    }
  }, [fetchActiveCard, fetchDrives, fetchSettings, handleScanCard, pushToast, reportError]);

  // Serialized FIFO settings save queue
  const settingsSaveQueueRef = useRef<Promise<void>>(Promise.resolve());

  const handleSaveSettings = useCallback(
    (newSettings: Partial<AppSettings>): Promise<void> => {
      const queuedSave = settingsSaveQueueRef.current
        .catch(() => {
          // Recover chain after previous error
        })
        .then(async () => {
          const data = await apiPost<SettingsApiResponse>('/api/settings', newSettings);
          setSettings(data.settings);
          setLocalCacheCount(data.local_cache_count || 0);
          setGdriveCacheCount(data.gdrive_cache_count || 0);
          if (data.local_folder_counts) setLocalFolderCounts(data.local_folder_counts);
          if (data.gdrive_folder_counts) setGdriveFolderCounts(data.gdrive_folder_counts);
          if (data.settings.matching_strictness) {
            setMatchingStrictness(data.settings.matching_strictness);
          }
          await fetchSummaryAndFiles();
          if (
            newSettings.cfx_path !== undefined &&
            sourceModeRef.current === 'card' &&
            activeCardRef.current &&
            filesRef.current.length === 0 &&
            !isScanningRef.current
          ) {
            void handleScanCard({ cardPathOverride: activeCardRef.current });
          }
        });

      settingsSaveQueueRef.current = queuedSave;
      return queuedSave;
    },
    [fetchSummaryAndFiles, handleScanCard]
  );

  const handleSwitchSourceMode = useCallback(
    async (nextMode: SourceMode, stagingPathOverride?: string) => {
      if (
        nextMode === sourceMode &&
        (nextMode === 'card' ||
          !stagingPathOverride ||
          sameNormalizedPath(activeCardRef.current, stagingPathOverride))
      ) {
        return;
      }
      try {
        await handleSaveSettings({
          active_source_mode: nextMode,
          ...(stagingPathOverride ? { staging_path: stagingPathOverride } : {}),
        });
        if (filesRef.current.length === 0 && !isScanningRef.current) {
          const latest = await fetchActiveCard();
          if (latest?.is_mounted && latest.card_path && !isScanningRef.current) {
            await handleScanCard({ cardPathOverride: latest.card_path });
          }
        }
      } catch (err) {
        reportError(err, 'Failed to Switch Source');
      }
    },
    [fetchActiveCard, handleSaveSettings, handleScanCard, reportError, sourceMode]
  );

  const handleSelectCardDrive = useCallback(
    async (mountpoint: string) => {
      if (
        sourceMode === 'card' &&
        sameNormalizedPath(activeCardRef.current, mountpoint) &&
        filesRef.current.length > 0
      ) {
        return;
      }
      try {
        await handleSaveSettings({
          cfx_path: mountpoint,
          active_source_mode: 'card',
        });
        if (filesRef.current.length === 0 && !isScanningRef.current) {
          await handleScanCard({ cardPathOverride: mountpoint });
        }
      } catch (err) {
        reportError(err, 'Failed to Switch Camera Card');
      }
    },
    [handleSaveSettings, handleScanCard, reportError, sourceMode]
  );

  const handleAddStagingSource = useCallback(async () => {
    try {
      const data = await apiPost<BrowseFolderResponse>('/api/browse-folder', {
        initial_dir: stagingPaths[0] || 'D:\\',
      });
      if (!data.path) return;
      const picked = data.path;
      const nextList = stagingPaths.some((p) => sameNormalizedPath(p, picked))
        ? stagingPaths
        : [...stagingPaths, picked];
      await handleSaveSettings({
        staging_paths: nextList,
        staging_path: picked,
        active_source_mode: 'staging',
      });
      if (filesRef.current.length === 0 && !isScanningRef.current) {
        const latest = await fetchActiveCard();
        if (latest?.is_mounted && latest.card_path && !isScanningRef.current) {
          await handleScanCard({ cardPathOverride: latest.card_path });
        }
      }
    } catch (err) {
      reportError(err, 'Failed to Add Quick Dump Source');
    }
  }, [fetchActiveCard, handleSaveSettings, handleScanCard, reportError, stagingPaths]);

  const handleRemoveStagingSource = useCallback(
    async (pathToRemove: string) => {
      try {
        const nextList = stagingPaths.filter((p) => !sameNormalizedPath(p, pathToRemove));
        const removedActive =
          sourceMode === 'staging' && sameNormalizedPath(activeCardRef.current, pathToRemove);
        const patch: Partial<AppSettings> = {
          staging_paths: nextList,
        };
        if (removedActive) {
          if (nextList.length > 0) {
            patch.staging_path = nextList[0];
            patch.active_source_mode = 'staging';
          } else {
            patch.staging_path = '';
            patch.active_source_mode = 'card';
          }
        }
        await handleSaveSettings(patch);
        if (removedActive && filesRef.current.length === 0 && !isScanningRef.current) {
          const latest = await fetchActiveCard();
          if (latest?.is_mounted && latest.card_path && !isScanningRef.current) {
            await handleScanCard({ cardPathOverride: latest.card_path });
          }
        }
      } catch (err) {
        reportError(err, 'Failed to Remove Source');
      }
    },
    [fetchActiveCard, handleSaveSettings, handleScanCard, reportError, sourceMode, stagingPaths]
  );

  const handleCleanPreviews = useCallback(
    async (cardPathOverride?: string, includeBackedUpPairs = true) => {
      const target = cardPathOverride || activeCardRef.current;
      if (!target) {
        pushToast('warning', 'No Source Selected', 'Select a card or Osmo drive before cleaning previews.');
        return;
      }
      setIsCleaningPreviews(true);
      try {
        const res = await apiPost<CleanPreviewsResponse>('/api/actions/clean-previews', {
          card_path: target,
          include_backed_up_pairs: includeBackedUpPairs,
        });
        if (res.preview_stats) {
          setPreviewStats(res.preview_stats);
        }
        const deletedCount = res.result?.deleted_count || 0;
        const freedBytes = res.result?.freed_bytes || 0;
        const freed = freedBytes > 0 ? ` (${formatBytes(freedBytes)})` : '';
        pushToast(
          deletedCount > 0 ? 'success' : 'info',
          deletedCount > 0 ? 'Low-Res Previews Cleaned' : 'No Cleanable Previews',
          deletedCount > 0
            ? `Removed ${deletedCount} preview file(s)${freed}.`
            : 'All remaining preview files belong to unbacked recordings.'
        );
      } catch (err) {
        reportError(err, 'Failed to Clean Low-Res Previews');
      } finally {
        setIsCleaningPreviews(false);
      }
    },
    [pushToast, reportError]
  );

  const handleEvictLocalCache = useCallback(
    async (targetGb?: number): Promise<CacheEvictionResult | null> => {
      setIsEvictingCache(true);
      try {
        const res = await apiPost<{
          success: boolean;
          result: CacheEvictionResult;
          local_save_storage?: LocalSaveStorageInfo | null;
        }>('/api/actions/evict-local-cache', {
          target_gb: targetGb,
        });
        if (res.local_save_storage) {
          setLocalSaveStorage(res.local_save_storage);
        }
        const evictedCount = res.result?.evicted_count || 0;
        const freedBytes = res.result?.freed_bytes || 0;
        pushToast(
          evictedCount > 0 ? 'success' : 'info',
          evictedCount > 0 ? 'Cloud Cache Freed' : 'Local Cache Checked',
          evictedCount > 0
            ? `Verified against Google Drive and freed ${evictedCount} local file(s) (${formatBytes(freedBytes)}).`
            : 'No eligible cloud-verified local files needed eviction.'
        );
        void fetchSummaryAndFiles();
        return res.result || null;
      } catch (err) {
        reportError(err, 'Failed to Evict Local Cache');
        return null;
      } finally {
        setIsEvictingCache(false);
      }
    },
    [fetchSummaryAndFiles, pushToast, reportError, setLocalSaveStorage]
  );

  const handleEjectDrive = useCallback(
    async (mountpoint: string) => {
      try {
        const res = await apiPost<{ success: boolean; message?: string }>('/api/drives/eject', {
          mountpoint,
        });
        pushToast(
          res.success ? 'success' : 'warning',
          res.success ? 'Device Released' : 'Could Not Release Device',
          res.message || `${mountpoint} released from Clean Sync polling.`
        );
        void fetchDrives();
      } catch (err) {
        reportError(err, 'Failed to Release Drive');
      }
    },
    [fetchDrives, pushToast, reportError]
  );

  const handleImportCredentials = useCallback(async () => {
    try {
      const data = await apiPost<{ success: boolean; cancelled?: boolean; message?: string }>(
        '/api/gdrive/import-credentials',
        {}
      );
      if (data.cancelled) return;
      await fetchGDriveStatus();
      pushToast(
        data.success ? 'success' : 'error',
        data.success ? 'OAuth Credentials Imported' : 'Invalid Credentials File',
        data.message || 'You can now authorize Google Drive.'
      );
    } catch (err) {
      reportError(err, 'Failed to Import credentials.json');
    }
  }, [fetchGDriveStatus, pushToast, reportError]);

  const handleOpenReceiptsFolder = useCallback(async () => {
    try {
      await apiPost<{ success: boolean; path?: string }>('/api/receipts/open-folder', {});
    } catch (err) {
      reportError(err, 'Could Not Open Receipts Folder');
    }
  }, [reportError]);

  const handleDownloadReceipt = useCallback(
    async (filename: string) => {
      try {
        const res = await fetch(`/api/receipts/${encodeURIComponent(filename)}`, {
          method: 'GET',
          headers: { 'X-App-Token': getAppToken() },
        });
        if (!res.ok) {
          throw new Error(`HTTP ${res.status} downloading verification receipt`);
        }
        const blob = await res.blob();
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = filename;
        document.body.appendChild(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      } catch (err) {
        reportError(err, 'Failed to Download Receipt CSV');
      }
    },
    [reportError]
  );

  const isExclusiveJobRunning =
    isScanning ||
    isIndexingCloud ||
    isIndexingLocal ||
    isDeleting ||
    isMockLoading;

  const isCurrentSourceCopying = useMemo(
    () => Boolean(activeCardPath && activeCopyPaths.some((p) => sameNormalizedPath(p, activeCardPath))),
    [activeCardPath, activeCopyPaths]
  );

  const isCurrentSourceSmartSyncing = useMemo(
    () => Boolean(activeCardPath && activeSmartSyncPaths.some((p) => sameNormalizedPath(p, activeCardPath))),
    [activeCardPath, activeSmartSyncPaths]
  );

  const isCurrentSourceUploading = useMemo(
    () =>
      Boolean(
        isUploadingDrive &&
          activeCardPath &&
          (!activeUploadSourcePath || sameNormalizedPath(activeUploadSourcePath, activeCardPath))
      ),
    [activeCardPath, activeUploadSourcePath, isUploadingDrive]
  );

  const isCurrentSourceBusy =
    isExclusiveJobRunning ||
    isCurrentSourceCopying ||
    isCurrentSourceSmartSyncing ||
    isCurrentSourceUploading;

  const isJobRunning =
    isExclusiveJobRunning ||
    isCopying ||
    isSmartSyncing ||
    isUploadingDrive;

  return {
    settings,
    sourceMode,
    stagingPaths,
    activeCardPath,
    isMounted,
    driveInfo,
    localSaveStorage,
    detectedDrives,
    gdriveStatus,
    files,
    stats,
    previewStats,
    localCacheCount,
    gdriveCacheCount,
    localFolderCounts,
    gdriveFolderCounts,
    matchingStrictness,
    logs,
    receipts,
    toasts,
    progressStore,
    isScanning,
    isCopying,
    isSmartSyncing,
    isUploadingDrive,
    isIndexingCloud,
    isIndexingLocal,
    isDeleting,
    isMockLoading,
    isCleaningPreviews,
    isEvictingCache,
    activeCopyPaths,
    activeSmartSyncPaths,
    isCurrentSourceCopying,
    isCurrentSourceSmartSyncing,
    isCurrentSourceUploading,
    isCurrentSourceBusy,
    uploadQueue,
    activeUploadSourcePath,
    isExclusiveJobRunning,
    isJobRunning,
    dismissToast,
    pushToast,
    fetchLogs,
    fetchReceipts,
    fetchLocalSaveStorage,
    handleScanCard,
    handleCopyNewToLocal,
    handleSmartUpload,
    handleUploadToGDrive,
    handleRemoveQueuedUpload,
    handleClearUploadQueue,
    handleConfirmDeleteFromCard,
    handleOpenLocal,
    handleConnectGDrive,
    handleDisconnectGDrive,
    handleImportCredentials,
    handleOpenReceiptsFolder,
    handleDownloadReceipt,
    handleRefreshCloudIndex,
    handleScanLocalBackup,
    handleGenerateMock,
    handleSaveSettings,
    handleSwitchSourceMode,
    handleSelectCardDrive,
    handleAddStagingSource,
    handleRemoveStagingSource,
    handleCleanPreviews,
    handleEvictLocalCache,
    handleEjectDrive,
  };
}
