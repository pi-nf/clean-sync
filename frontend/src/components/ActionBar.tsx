import React, { useRef } from 'react';
import {
  Copy,
  RefreshCw,
  HardDrive,
  Cloud,
  UploadCloud,
  Trash2,
  ListPlus,
  AlertTriangle,
  Zap,
  Sparkles,
  Database,
} from 'lucide-react';
import type { LocalSaveStorageInfo, PreviewStats, SmartDeleteSourceMode } from '../types';
import { formatBytes } from '../utils/formatters';

interface ActionBarProps {
  onCopyNewToLocal: () => void;
  onSmartUpload?: () => void;
  onUploadToGDrive: () => void;
  onDeleteFromCard: () => void;
  onDeleteCloudOnly?: () => void;
  onDeleteLocalOnly?: () => void;
  onRefreshCloudIndex: () => void;
  onScanLocalBackup: () => void;
  onCleanPreviews?: () => void;
  onChangeSmartDeleteMode?: (mode: SmartDeleteSourceMode) => void;
  onToggleLocalCacheMode?: () => void;
  isBusy: boolean;
  isExclusiveBusy: boolean;
  isStagingMode?: boolean;
  isCopyTargetOverlapping?: boolean;
  localSaveStorage?: LocalSaveStorageInfo | null;
  missingLocalBytes?: number;
  selectedMissingLocalBytes?: number;
  isCopying: boolean;
  isSmartSyncing?: boolean;
  isUploadingDrive: boolean;
  isDeleting: boolean;
  isIndexingCloud: boolean;
  isIndexingLocal: boolean;
  isCleaningPreviews?: boolean;
  isDriveAuthenticated: boolean;
  missingLocalCount: number;
  missingCloudCount: number;
  safeToDeleteCount: number;
  cloudOnlyDeleteCount?: number;
  localOnlyDeleteCount?: number;
  selectedCount: number;
  selectedMissingLocalCount: number;
  selectedMissingCloudCount: number;
  selectedSafeToDeleteCount: number;
  selectedCloudOnlyDeleteCount?: number;
  selectedLocalOnlyDeleteCount?: number;
  localCacheCount: number;
  gdriveCacheCount: number;
  smartDeleteSourceMode?: SmartDeleteSourceMode;
  localCacheMode?: boolean;
  previewStats?: PreviewStats | null;
  hasAnySource?: boolean;
  embedded?: boolean;
}

const SMART_MODE_LABELS: Record<SmartDeleteSourceMode, { short: string; title: string }> = {
  cloud_verified: {
    short: 'Free After Cloud',
    title: 'Safest: keep on source until MD5-verified in both Local Backup and Google Drive',
  },
  after_local_copy: {
    short: 'Free Per File',
    title: 'Fast dump: delete each file from source immediately after atomic local copy + MD5 verification, then upload to Drive',
  },
  never: {
    short: 'Keep Source',
    title: 'Never delete from source automatically during Smart Upload',
  },
};

export const ActionBar: React.FC<ActionBarProps> = React.memo(({
  onCopyNewToLocal,
  onSmartUpload,
  onUploadToGDrive,
  onDeleteFromCard,
  onDeleteCloudOnly,
  onDeleteLocalOnly,
  onRefreshCloudIndex,
  onScanLocalBackup,
  onCleanPreviews,
  onChangeSmartDeleteMode,
  onToggleLocalCacheMode,
  isBusy,
  isExclusiveBusy,
  isStagingMode = false,
  isCopyTargetOverlapping = false,
  localSaveStorage = null,
  missingLocalBytes = 0,
  selectedMissingLocalBytes = 0,
  isCopying,
  isSmartSyncing = false,
  isUploadingDrive,
  isDeleting,
  isIndexingCloud,
  isIndexingLocal,
  isCleaningPreviews = false,
  isDriveAuthenticated,
  missingLocalCount,
  missingCloudCount,
  safeToDeleteCount,
  cloudOnlyDeleteCount = 0,
  localOnlyDeleteCount = 0,
  selectedCount,
  selectedMissingLocalCount,
  selectedMissingCloudCount,
  selectedSafeToDeleteCount,
  selectedCloudOnlyDeleteCount = 0,
  selectedLocalOnlyDeleteCount = 0,
  localCacheCount,
  gdriveCacheCount,
  smartDeleteSourceMode = 'cloud_verified',
  localCacheMode = false,
  previewStats = null,
  hasAnySource = true,
  embedded = false,
}) => {
  const lastActionClickRef = useRef<{ copy: number; localScan: number; cloudIndex: number; smart: number }>({
    copy: 0,
    localScan: 0,
    cloudIndex: 0,
    smart: 0,
  });

  const guardBurstClick = (key: 'copy' | 'localScan' | 'cloudIndex' | 'smart', fn: () => void) => {
    const now = Date.now();
    if (now - lastActionClickRef.current[key] < 400) return;
    lastActionClickRef.current[key] = now;
    fn();
  };

  const isSelectionMode = selectedCount > 0;

  const effectiveMissingLocal = isSelectionMode ? selectedMissingLocalCount : missingLocalCount;
  const effectiveMissingLocalBytes = isSelectionMode ? selectedMissingLocalBytes : missingLocalBytes;
  const copyBlockedByOverlap = isStagingMode && isCopyTargetOverlapping;
  const canCopy = !copyBlockedByOverlap && !isExclusiveBusy && !isCopying && !isSmartSyncing && effectiveMissingLocal > 0;

  const isLowLocalSpace =
    canCopy &&
    localSaveStorage !== null &&
    Number.isFinite(localSaveStorage.free_bytes) &&
    Number.isFinite(effectiveMissingLocalBytes) &&
    effectiveMissingLocalBytes > localSaveStorage.free_bytes;

  const effectiveMissingCloud = isSelectionMode ? selectedMissingCloudCount : missingCloudCount;
  const canUpload = !isExclusiveBusy && isDriveAuthenticated && effectiveMissingCloud > 0;
  const isQueueAction = isUploadingDrive && canUpload;

  const effectiveSafeToDelete = isSelectionMode ? selectedSafeToDeleteCount : safeToDeleteCount;
  const canDelete = !isBusy && effectiveSafeToDelete > 0;

  const effectiveCloudOnlyToDelete = isSelectionMode ? selectedCloudOnlyDeleteCount : cloudOnlyDeleteCount;
  const canDeleteCloudOnly = Boolean(onDeleteCloudOnly) && !isBusy && effectiveCloudOnlyToDelete > 0;
  const hasCloudOnlyOption = Boolean(onDeleteCloudOnly) && effectiveCloudOnlyToDelete > 0;

  const effectiveLocalOnlyToDelete = isSelectionMode ? selectedLocalOnlyDeleteCount : localOnlyDeleteCount;
  const canDeleteLocalOnly = Boolean(onDeleteLocalOnly) && !isBusy && effectiveLocalOnlyToDelete > 0;
  const hasLocalOnlyOption = Boolean(onDeleteLocalOnly) && effectiveLocalOnlyToDelete > 0;

  const showSingleCopySplit = hasLocalOnlyOption || hasCloudOnlyOption;

  const smartPendingCount = Math.max(effectiveMissingLocal, effectiveMissingCloud);
  const canSmartUpload =
    Boolean(onSmartUpload) &&
    hasAnySource &&
    !copyBlockedByOverlap &&
    !isExclusiveBusy &&
    !isSmartSyncing &&
    isDriveAuthenticated &&
    (smartPendingCount > 0 || (smartDeleteSourceMode !== 'never' && effectiveSafeToDelete > 0));

  const cleanablePreviews = previewStats?.cleanable_count || 0;
  const cleanablePreviewBytes = previewStats?.cleanable_bytes || 0;
  const canCleanPreviews = Boolean(onCleanPreviews) && !isBusy && !isCleaningPreviews && cleanablePreviews > 0;

  return (
    <div
      className={
        embedded
          ? 'bg-[#0b0b0c] border border-[#27272a] rounded p-3'
          : 'bg-[#0b0b0c] border border-[#27272a] rounded p-3.5'
      }
    >
      {/* Smart Upload Pipeline Row */}
      {onSmartUpload && (
        <div className="mb-2.5 pb-2.5 border-b border-[#27272a] flex flex-col gap-2">
          <div className="flex items-stretch gap-2">
            <button
              type="button"
              onClick={() => guardBurstClick('smart', onSmartUpload)}
              disabled={!canSmartUpload}
              className={`flex-1 h-10 flex items-center justify-center gap-2 px-3 rounded text-xs tracking-wide transition-colors border ${
                canSmartUpload
                  ? 'bg-[#ededed] hover:bg-white text-[#0b0b0c] border-[#ededed] font-semibold cursor-pointer'
                  : 'bg-[#121214] text-[#71717a] border-[#27272a] font-medium cursor-not-allowed opacity-60'
              }`}
              title={
                !isDriveAuthenticated
                  ? 'Connect Google Drive in Settings to enable Smart Upload'
                  : copyBlockedByOverlap
                  ? 'Local Backup folder overlaps this source'
                  : isSmartSyncing
                  ? 'Smart Upload pipeline is running...'
                  : 'One-click offload: download locally and pipeline to Google Drive'
              }
            >
              <Zap className={`w-3.5 h-3.5 shrink-0 ${isSmartSyncing ? 'animate-pulse' : ''}`} />
              <span className="truncate">
                {isSmartSyncing
                  ? 'Smart Syncing...'
                  : isSelectionMode
                  ? 'Smart Upload Selected'
                  : 'Smart Upload'}
              </span>
              <span
                className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 ${
                  canSmartUpload
                    ? 'bg-[#0b0b0c]/15 text-[#0b0b0c]'
                    : 'bg-[#1c1c1f] text-[#71717a]'
                }`}
              >
                {smartPendingCount}
              </span>
            </button>

            {cleanablePreviews > 0 && onCleanPreviews && (
              <button
                type="button"
                onClick={onCleanPreviews}
                disabled={!canCleanPreviews}
                title={`Delete ${cleanablePreviews} low-res preview files (${formatBytes(cleanablePreviewBytes)}) without touching originals`}
                className={`h-10 flex items-center gap-1.5 px-2.5 rounded text-[11px] font-medium border transition-colors shrink-0 ${
                  canCleanPreviews
                    ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#d9a036] border-[#27272a] hover:border-[#3f3f46] cursor-pointer'
                    : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-60'
                }`}
              >
                <Sparkles className={`w-3.5 h-3.5 shrink-0 ${isCleaningPreviews ? 'animate-spin' : ''}`} />
                <span className="hidden sm:inline">
                  {isCleaningPreviews ? 'Cleaning...' : 'Clean Previews'}
                </span>
                <span className="px-1.5 py-0.5 rounded bg-[#1c1c1f] text-[10px] font-mono text-[#ededed]">
                  {cleanablePreviews}
                </span>
              </button>
            )}
          </div>

          {/* Inline Pipeline Mode Controls */}
          <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px]">
            {onChangeSmartDeleteMode && (
              <div className="flex items-center gap-1 bg-[#121214] border border-[#27272a] rounded p-0.5">
                {(['cloud_verified', 'after_local_copy', 'never'] as SmartDeleteSourceMode[]).map((mode) => {
                  const active = smartDeleteSourceMode === mode;
                  return (
                    <button
                      key={mode}
                      type="button"
                      onClick={() => onChangeSmartDeleteMode(mode)}
                      title={SMART_MODE_LABELS[mode].title}
                      className={`px-2 py-1 rounded text-[10px] font-medium transition-colors cursor-pointer ${
                        active
                          ? 'bg-[#27272a] text-[#ededed] border border-[#3f3f46]'
                          : 'text-[#8e8e98] hover:text-[#ededed] border border-transparent'
                      }`}
                    >
                      {SMART_MODE_LABELS[mode].short}
                    </button>
                  );
                })}
              </div>
            )}

            {onToggleLocalCacheMode && (
              <button
                type="button"
                onClick={onToggleLocalCacheMode}
                title="Rolling Local Cloud Cache: automatically evict oldest local copies when free disk falls below threshold (only after live Google Drive MD5 verification)"
                className={`flex items-center gap-1.5 px-2 py-1 rounded border text-[10px] font-medium transition-colors cursor-pointer ${
                  localCacheMode
                    ? 'bg-[#1c1c1f] text-[#4cc38a] border-[#3f3f46]'
                    : 'bg-[#121214] text-[#8e8e98] border-[#27272a] hover:border-[#3f3f46] hover:text-[#ededed]'
                }`}
              >
                <Database className="w-3 h-3 shrink-0" />
                <span>Cache Mode: {localCacheMode ? 'ON' : 'OFF'}</span>
              </button>
            )}
          </div>
        </div>
      )}

      {/* 3 Columns x 2 Rows Action Grid */}
      <div className="grid grid-cols-3 grid-rows-2 gap-2 w-full">
        {/* Row 1, Col 1: Copy New */}
        <button
          type="button"
          onClick={() => guardBurstClick('copy', onCopyNewToLocal)}
          disabled={!canCopy}
          className={`col-start-1 row-start-1 h-10 flex items-center justify-center space-x-2 px-3 py-2 rounded font-semibold text-xs tracking-wide transition-colors border ${
            canCopy
              ? isLowLocalSpace
                ? 'bg-[#1c1c1f] hover:bg-[#27272a] text-[#ededed] border-[#d9a036] cursor-pointer'
                : 'bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] border-[#27272a] hover:border-[#60a5fa] cursor-pointer'
              : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
          }`}
          title={
            copyBlockedByOverlap
              ? 'Target local backup directory overlaps this folder — choose a separate backup drive in Settings'
              : isCopying
              ? 'Copying in progress...'
              : isExclusiveBusy
              ? 'Another operation is currently running'
              : isLowLocalSpace && localSaveStorage
              ? `Low space on ${localSaveStorage.path}: needs ${formatBytes(effectiveMissingLocalBytes)}, only ${formatBytes(localSaveStorage.free_bytes)} free. Click to copy until full.`
              : canCopy
              ? `Copy ${effectiveMissingLocal} file${effectiveMissingLocal === 1 ? '' : 's'} to separate local backup`
              : isSelectionMode
              ? 'All selected files are already backed up locally'
              : 'No new files missing from local backup'
          }
        >
          {isLowLocalSpace ? (
            <AlertTriangle className="w-3.5 h-3.5 shrink-0 text-[#d9a036]" />
          ) : (
            <Copy className={`w-3.5 h-3.5 shrink-0 text-[#60a5fa] ${isCopying ? 'animate-pulse' : ''}`} />
          )}
          <span className="truncate">{isCopying ? 'Copying...' : 'Copy New'}</span>
          <span
            className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 ${
              canCopy ? 'bg-[#27272a] text-[#ededed]' : 'bg-[#1c1c1f] text-[#71717a]'
            }`}
          >
            {effectiveMissingLocal}
          </span>
        </button>

        {/* Row 2, Col 1: Local: {count} */}
        <button
          type="button"
          onClick={() => guardBurstClick('localScan', onScanLocalBackup)}
          disabled={isBusy}
          title={
            isIndexingLocal
              ? 'Indexing local backup directories...'
              : isBusy
              ? 'Another operation is currently running'
              : `Local Backup: ${localCacheCount.toLocaleString()} files indexed. Click to refresh index.`
          }
          className="group col-start-1 row-start-2 h-10 flex items-center justify-center space-x-2 px-3 py-2 rounded bg-[#121214] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-xs font-mono transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed select-none"
        >
          <div className="relative w-3.5 h-3.5 flex items-center justify-center shrink-0">
            {isIndexingLocal ? (
              <RefreshCw className="w-3.5 h-3.5 text-[#60a5fa] animate-spin" />
            ) : (
              <>
                <HardDrive className="w-3.5 h-3.5 text-[#60a5fa] group-hover:opacity-0 transition-opacity" />
                <RefreshCw className="w-3.5 h-3.5 text-[#ededed] absolute inset-0 opacity-0 group-hover:opacity-100 transition-opacity" />
              </>
            )}
          </div>
          <span className="text-[#8e8e98] group-hover:text-[#ededed] transition-colors truncate">
            {isIndexingLocal ? 'Indexing...' : 'Local:'}
          </span>
          <strong className="text-[#ededed] font-bold shrink-0">{localCacheCount}</strong>
        </button>

        {/* Row 1, Col 2: Upload New / Queue Upload */}
        <button
          type="button"
          onClick={onUploadToGDrive}
          disabled={!canUpload}
          className={`col-start-2 row-start-1 h-10 flex items-center justify-center space-x-2 px-3 py-2 rounded font-semibold text-xs tracking-wide transition-colors border ${
            isQueueAction
              ? 'bg-[#1c1c1f] hover:bg-[#27272a] text-[#ededed] border-[#a78bfa] cursor-pointer'
              : isUploadingDrive
              ? 'bg-[#121214] text-[#a78bfa] border-[#27272a] cursor-wait'
              : canUpload
              ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] border-[#27272a] hover:border-[#a78bfa] cursor-pointer'
              : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
          }`}
          title={
            !isDriveAuthenticated
              ? 'Connect Google Drive in Settings to upload'
              : isQueueAction
              ? `Queue ${effectiveMissingCloud} file${effectiveMissingCloud === 1 ? '' : 's'} to upload next`
              : isUploadingDrive
              ? 'Uploading in progress...'
              : isExclusiveBusy
              ? 'Another operation is currently running'
              : canUpload
              ? `Upload ${effectiveMissingCloud} file${effectiveMissingCloud === 1 ? '' : 's'} to Google Drive`
              : isSelectionMode
              ? 'All selected files are already in Google Drive'
              : 'No new files missing from Google Drive'
          }
        >
          {isQueueAction ? (
            <ListPlus className="w-3.5 h-3.5 shrink-0 text-[#a78bfa]" />
          ) : (
            <UploadCloud className={`w-3.5 h-3.5 shrink-0 text-[#a78bfa] ${isUploadingDrive ? 'animate-pulse' : ''}`} />
          )}
          <span className="truncate">
            {isQueueAction ? 'Queue Upload' : isUploadingDrive ? 'Uploading...' : 'Upload New'}
          </span>
          <span
            className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 ${
              canUpload ? 'bg-[#27272a] text-[#ededed]' : 'bg-[#1c1c1f] text-[#71717a]'
            }`}
          >
            {effectiveMissingCloud}
          </span>
        </button>

        {/* Row 2, Col 2: Cloud: {count} */}
        <button
          type="button"
          onClick={() => guardBurstClick('cloudIndex', onRefreshCloudIndex)}
          disabled={isBusy}
          title={
            isIndexingCloud
              ? 'Indexing Google Drive...'
              : isBusy
              ? 'Another operation is currently running'
              : `Google Drive: ${gdriveCacheCount.toLocaleString()} files indexed. Click to refresh index.`
          }
          className="group col-start-2 row-start-2 h-10 flex items-center justify-center space-x-2 px-3 py-2 rounded bg-[#121214] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-xs font-mono transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed select-none"
        >
          <div className="relative w-3.5 h-3.5 flex items-center justify-center shrink-0">
            {isIndexingCloud ? (
              <RefreshCw className="w-3.5 h-3.5 text-[#a78bfa] animate-spin" />
            ) : (
              <>
                <Cloud className="w-3.5 h-3.5 text-[#a78bfa] group-hover:opacity-0 transition-opacity" />
                <RefreshCw className="w-3.5 h-3.5 text-[#ededed] absolute inset-0 opacity-0 group-hover:opacity-100 transition-opacity" />
              </>
            )}
          </div>
          <span className="text-[#8e8e98] group-hover:text-[#ededed] transition-colors truncate">
            {isIndexingCloud ? 'Indexing...' : 'Cloud:'}
          </span>
          <strong className="text-[#ededed] font-bold shrink-0">{gdriveCacheCount}</strong>
        </button>

        {/* Col 3: Delete Safe / Single-Copy */}
        {showSingleCopySplit ? (
          <>
            <button
              type="button"
              onClick={onDeleteFromCard}
              disabled={!canDelete}
              className={`col-start-3 row-start-1 h-10 flex items-center justify-center space-x-2 px-3 py-2 rounded font-semibold text-xs tracking-wide transition-colors border ${
                canDelete
                  ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#e5484d] border-[#e5484d]/60 hover:border-[#e5484d] cursor-pointer'
                  : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
              }`}
              title={
                isDeleting
                  ? 'Deletion in progress...'
                  : isBusy
                  ? 'Another operation is currently running'
                  : canDelete
                  ? isStagingMode
                    ? `Delete ${effectiveSafeToDelete} backed-up file${effectiveSafeToDelete === 1 ? '' : 's'} from local folder`
                    : `Delete ${effectiveSafeToDelete} backed-up file${effectiveSafeToDelete === 1 ? '' : 's'} from external card`
                  : isSelectionMode
                  ? 'None of the selected files are backed up'
                  : isStagingMode
                  ? 'No independently backed-up files in this folder'
                  : 'No fully backed-up files on external card eligible for default deletion'
              }
            >
              <Trash2 className="w-3.5 h-3.5 shrink-0" />
              <span className="truncate">
                {isDeleting
                  ? 'Deleting...'
                  : isSelectionMode
                  ? 'Delete Selected'
                  : isStagingMode
                  ? 'Delete Folder'
                  : 'Delete Safe'}
              </span>
              <span
                className={`px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 ${
                  canDelete ? 'bg-[#e5484d]/15 text-[#e5484d]' : 'bg-[#1c1c1f] text-[#71717a]'
                }`}
              >
                {effectiveSafeToDelete}
              </span>
            </button>

            {hasLocalOnlyOption && hasCloudOnlyOption ? (
              <div className="col-start-3 row-start-2 grid grid-cols-2 gap-1.5 h-10">
                <button
                  type="button"
                  onClick={onDeleteLocalOnly}
                  disabled={!canDeleteLocalOnly}
                  className={`h-10 flex items-center justify-center space-x-1 px-2 py-2 rounded font-semibold text-[11px] tracking-wide transition-colors border ${
                    canDeleteLocalOnly
                      ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#60a5fa] border-[#27272a] hover:border-[#60a5fa] cursor-pointer'
                      : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
                  }`}
                  title={`Delete ${effectiveLocalOnlyToDelete} local-only file${effectiveLocalOnlyToDelete === 1 ? '' : 's'} (live-verified against local backup MD5)`}
                >
                  <HardDrive className="w-3.5 h-3.5 shrink-0" />
                  <span className="truncate">{isDeleting ? '...' : 'Local'}</span>
                  <span className="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 bg-[#1c1c1f]">
                    {effectiveLocalOnlyToDelete}
                  </span>
                </button>

                <button
                  type="button"
                  onClick={onDeleteCloudOnly}
                  disabled={!canDeleteCloudOnly}
                  className={`h-10 flex items-center justify-center space-x-1 px-2 py-2 rounded font-semibold text-[11px] tracking-wide transition-colors border ${
                    canDeleteCloudOnly
                      ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#a78bfa] border-[#27272a] hover:border-[#a78bfa] cursor-pointer'
                      : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
                  }`}
                  title={`Delete ${effectiveCloudOnlyToDelete} cloud-only file${effectiveCloudOnlyToDelete === 1 ? '' : 's'} (live-verified against Google Drive MD5)`}
                >
                  <Cloud className="w-3.5 h-3.5 shrink-0" />
                  <span className="truncate">{isDeleting ? '...' : 'Cloud'}</span>
                  <span className="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 bg-[#1c1c1f]">
                    {effectiveCloudOnlyToDelete}
                  </span>
                </button>
              </div>
            ) : hasLocalOnlyOption ? (
              <button
                type="button"
                onClick={onDeleteLocalOnly}
                disabled={!canDeleteLocalOnly}
                className={`col-start-3 row-start-2 h-10 flex items-center justify-center space-x-2 px-3 py-2 rounded font-semibold text-xs tracking-wide transition-colors border ${
                  canDeleteLocalOnly
                    ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#60a5fa] border-[#27272a] hover:border-[#60a5fa] cursor-pointer'
                    : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
                }`}
                title={`Delete ${effectiveLocalOnlyToDelete} local-only file${effectiveLocalOnlyToDelete === 1 ? '' : 's'} (live-verified against local backup MD5)`}
              >
                <HardDrive className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">{isDeleting ? 'Deleting...' : 'Delete Local-Only'}</span>
                <span className="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 bg-[#1c1c1f]">
                  {effectiveLocalOnlyToDelete}
                </span>
              </button>
            ) : (
              <button
                type="button"
                onClick={onDeleteCloudOnly}
                disabled={!canDeleteCloudOnly}
                className={`col-start-3 row-start-2 h-10 flex items-center justify-center space-x-2 px-3 py-2 rounded font-semibold text-xs tracking-wide transition-colors border ${
                  canDeleteCloudOnly
                    ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#a78bfa] border-[#27272a] hover:border-[#a78bfa] cursor-pointer'
                    : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
                }`}
                title={`Delete ${effectiveCloudOnlyToDelete} cloud-only file${effectiveCloudOnlyToDelete === 1 ? '' : 's'} (live-verified against Google Drive MD5)`}
              >
                <Cloud className="w-3.5 h-3.5 shrink-0" />
                <span className="truncate">{isDeleting ? 'Deleting...' : 'Delete Cloud-Only'}</span>
                <span className="px-1.5 py-0.5 rounded text-[10px] font-mono font-bold shrink-0 bg-[#1c1c1f]">
                  {effectiveCloudOnlyToDelete}
                </span>
              </button>
            )}
          </>
        ) : (
          <button
            type="button"
            onClick={onDeleteFromCard}
            disabled={!canDelete}
            className={`col-start-3 row-start-1 row-span-2 h-full min-h-[88px] flex flex-col items-center justify-center p-2 rounded font-semibold text-xs tracking-wide transition-colors border ${
              canDelete
                ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#e5484d] border-[#e5484d]/60 hover:border-[#e5484d] cursor-pointer'
                : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
            }`}
            title={
              isDeleting
                ? 'Deletion in progress...'
                : isBusy
                ? 'Another operation is currently running'
                : canDelete
                ? isStagingMode
                  ? `Delete ${effectiveSafeToDelete} backed-up file${effectiveSafeToDelete === 1 ? '' : 's'} from local folder`
                  : `Delete ${effectiveSafeToDelete} backed-up file${effectiveSafeToDelete === 1 ? '' : 's'} from external card`
                : isSelectionMode
                ? 'None of the selected files are backed up'
                : isStagingMode
                ? 'No independently backed-up files in this folder'
                : 'No fully backed-up files on external card eligible for default deletion'
            }
          >
            <Trash2 className="w-4 h-4 mb-1 shrink-0" />
            <span className="text-center font-semibold">
              {isDeleting ? 'Deleting...' : isStagingMode ? 'Delete from Folder' : 'Delete from Card'}
            </span>
            <span
              className={`mt-1 px-2 py-0.5 rounded text-xs font-bold font-mono ${
                canDelete ? 'bg-[#e5484d]/15 text-[#e5484d]' : 'bg-[#1c1c1f] text-[#71717a]'
              }`}
            >
              {effectiveSafeToDelete}
            </span>
          </button>
        )}
      </div>
    </div>
  );
});
ActionBar.displayName = 'ActionBar';
