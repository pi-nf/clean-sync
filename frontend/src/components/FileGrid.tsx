import React, { useState, useEffect, useLayoutEffect, useRef, useCallback } from 'react';
import { useWindowVirtualizer } from '@tanstack/react-virtual';
import {
  HardDrive,
  Cloud,
  Play,
  Volume2,
  Folder,
  UploadCloud,
  Copy,
  Trash2,
} from 'lucide-react';
import type { CardFile } from '../types';
import { formatBytes } from '../utils/formatters';
import { buildThumbnailUrl } from '../api/client';
import { isAudioExtension, isVideoExtension } from '../constants';

function isSafeHttpUrl(url?: string | null): url is string {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

const FALLBACK_THUMBNAIL_DATA_URI =
  'data:image/svg+xml;utf8,<svg xmlns="http://www.w3.org/2000/svg" width="320" height="240" fill="%2318181b"><rect width="320" height="240"/><text x="50%" y="50%" dominant-baseline="middle" text-anchor="middle" fill="%2352525b" font-family="monospace" font-size="12">PREVIEW</text></svg>';

function computeGridColumns(viewportWidth: number): number {
  if (viewportWidth >= 1536) return 8;
  if (viewportWidth >= 1280) return 6;
  if (viewportWidth >= 1024) return 5;
  if (viewportWidth >= 768) return 4;
  if (viewportWidth >= 640) return 3;
  return 2;
}

interface FileGridCardProps {
  file: CardFile;
  isSelected: boolean;
  isUploadDisabled: boolean;
  onToggleSelect: (relPath: string) => void;
  onOpenLocal: (localPath?: string | null) => void;
  onUploadSingle: (relPath: string) => void;
}

const FileGridCard: React.FC<FileGridCardProps> = React.memo(({
  file,
  isSelected,
  isUploadDisabled,
  onToggleSelect,
  onOpenLocal,
  onUploadSingle,
}) => {
  const isVideo = isVideoExtension(file.extension);
  const isAudio = isAudioExtension(file.extension);
  const extLabel = file.extension.replace('.', '').toUpperCase();
  const dateDisplay = file.capture_date ? file.capture_date.split(' ')[0] : 'N/A';

  const localOk = file.local_status === 'MATCHED';
  const cloudOk = file.gdrive_status === 'MATCHED';
  const safeDriveUrl = cloudOk && isSafeHttpUrl(file.gdrive_link) ? file.gdrive_link : null;
  const canOpenLocal = localOk && Boolean(file.local_path);
  const canOpenCloud = cloudOk && Boolean(safeDriveUrl);
  const thumbUrl = buildThumbnailUrl(file);

  const handlePreviewKeyDown = (e: React.KeyboardEvent<HTMLDivElement>) => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      onToggleSelect(file.rel_path);
    }
  };

  return (
    <div
      className={`group relative border rounded overflow-hidden transition-colors flex flex-col ${
        isSelected
          ? 'border-[#ededed] bg-[#1c1c1f]'
          : 'border-[#27272a] hover:border-[#3f3f46] bg-[#0b0b0c]'
      }`}
    >
      {/* Top: Keyboard-accessible Low-res Preview Image */}
      <div
        role="button"
        tabIndex={0}
        aria-pressed={isSelected}
        aria-label={`Toggle selection for ${file.filename}`}
        onClick={() => onToggleSelect(file.rel_path)}
        onKeyDown={handlePreviewKeyDown}
        className="relative w-full aspect-[4/3] bg-[#000000] overflow-hidden flex items-center justify-center cursor-pointer select-none focus:outline-none focus-visible:ring-1 focus-visible:ring-[#ededed]"
      >
        <img
          src={thumbUrl}
          alt={file.filename}
          loading="lazy"
          decoding="async"
          className="w-full h-full object-cover transition-transform duration-200 group-hover:scale-[1.03]"
          onError={(e) => {
            const img = e.currentTarget;
            if (img.src !== FALLBACK_THUMBNAIL_DATA_URI) {
              img.src = FALLBACK_THUMBNAIL_DATA_URI;
            }
          }}
        />

        {/* Selection Checkbox (top-left) */}
        <div
          className="absolute top-2 left-2 z-10"
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <input
            type="checkbox"
            checked={isSelected}
            onChange={() => onToggleSelect(file.rel_path)}
            aria-label={`Select ${file.filename}`}
            className="w-4 h-4 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#ededed] focus:ring-[#ededed] cursor-pointer"
          />
        </div>

        {/* Format Badge (top-right) */}
        <span className="absolute top-2 right-2 z-10 px-1.5 py-0.5 rounded bg-[#0b0b0c]/90 text-[10px] font-mono font-bold text-[#ededed] border border-[#27272a]">
          {extLabel}
        </span>

        {/* Video Play Badge Overlay */}
        {isVideo && (
          <div className="absolute inset-0 flex items-center justify-center pointer-events-none" aria-hidden="true">
            <div className="w-8 h-8 rounded-full bg-[#0b0b0c]/85 border border-[#3f3f46] flex items-center justify-center">
              <Play className="w-3.5 h-3.5 fill-[#ededed] text-[#ededed] ml-0.5" />
            </div>
          </div>
        )}

        {/* Audio Badge Overlay */}
        {isAudio && (
          <div className="absolute inset-0 flex items-center justify-center pointer-events-none" aria-hidden="true">
            <div className="w-8 h-8 rounded-full bg-[#0b0b0c]/85 border border-[#d9a036]/50 flex items-center justify-center">
              <Volume2 className="w-3.5 h-3.5 text-[#d9a036]" />
            </div>
          </div>
        )}
      </div>

      {/* Bottom: Metadata & Storage Status Icons */}
      <div className="p-2.5 bg-[#0b0b0c] border-t border-[#27272a] flex flex-col justify-between space-y-1.5">
        <div className="flex items-center justify-between gap-1">
          <span
            className="text-xs font-medium text-[#ededed] truncate font-mono tracking-tight"
            title={file.filename}
          >
            {file.filename}
          </span>
          <span className="text-[10px] font-mono text-[#8e8e98] font-medium shrink-0">
            {formatBytes(file.file_size)}
          </span>
        </div>

        <div className="flex items-center justify-between gap-1 pt-0.5">
          <span className="text-[10px] font-mono text-[#71717a] truncate" title={file.capture_date}>
            {dateDisplay}
          </span>

          <div className="flex items-center space-x-2 shrink-0">
            {/* Local Storage Icon */}
            <button
              type="button"
              disabled={!canOpenLocal}
              aria-label={
                canOpenLocal
                  ? `Reveal ${file.filename} in File Explorer`
                  : localOk
                  ? `${file.filename} backed up locally`
                  : `${file.filename} not stored in local backup`
              }
              onClick={(e) => {
                e.stopPropagation();
                if (canOpenLocal && file.local_path) {
                  onOpenLocal(file.local_path);
                }
              }}
              className={`p-0.5 transition-colors ${
                canOpenLocal
                  ? 'text-[#60a5fa] hover:text-[#ededed] cursor-pointer'
                  : localOk
                  ? 'text-[#60a5fa] cursor-default'
                  : 'text-[#52525b] cursor-default'
              }`}
              title={
                canOpenLocal
                  ? `Local Backup: ${file.local_path}\nClick to open in Windows File Explorer`
                  : localOk
                  ? 'Local Backup: Backed up on disk'
                  : 'Not stored in local backup'
              }
            >
              <HardDrive className="w-3.5 h-3.5" />
            </button>

            {/* Cloud Storage Icon */}
            <button
              type="button"
              disabled={cloudOk ? !canOpenCloud : isUploadDisabled}
              aria-label={
                canOpenCloud
                  ? `Open ${file.filename} in Google Drive`
                  : cloudOk
                  ? `${file.filename} backed up in Google Drive`
                  : `Upload ${file.filename} to Google Drive`
              }
              onClick={(e) => {
                e.stopPropagation();
                if (safeDriveUrl) {
                  window.open(safeDriveUrl, '_blank', 'noopener,noreferrer');
                } else if (!cloudOk && !isUploadDisabled) {
                  onUploadSingle(file.rel_path);
                }
              }}
              className={`p-0.5 transition-colors ${
                canOpenCloud
                  ? 'text-[#a78bfa] hover:text-[#ededed] cursor-pointer'
                  : cloudOk
                  ? 'text-[#a78bfa] cursor-default'
                  : isUploadDisabled
                  ? 'text-[#3f3f46] cursor-not-allowed'
                  : 'text-[#71717a] hover:text-[#a78bfa] cursor-pointer'
              }`}
              title={
                canOpenCloud
                  ? `Google Drive: ${file.filename}\nClick to view in Google Drive`
                  : cloudOk
                  ? `Google Drive: ${file.filename} (backed up)`
                  : isUploadDisabled
                  ? 'Upload unavailable while another operation is running or Drive is disconnected'
                  : 'Not stored in Google Drive\nClick to upload to Google Drive'
              }
            >
              <Cloud className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      </div>
    </div>
  );
});
FileGridCard.displayName = 'FileGridCard';

interface FileGridProps {
  files: CardFile[];
  selectedRelPaths: Set<string>;
  selectedMissingLocalCount: number;
  selectedMissingCloudCount: number;
  selectedSafeToDeleteCount: number;
  isBusy: boolean;
  isExclusiveBusy: boolean;
  isCopying: boolean;
  isUploadingDrive: boolean;
  isDriveAuthenticated: boolean;
  isStagingMode?: boolean;
  isCopyTargetOverlapping?: boolean;
  onToggleSelect: (relPath: string) => void;
  onOpenLocal: (localPath?: string | null) => void;
  onUploadSelectedToDrive: () => void;
  onCopySelectedToLocal: () => void;
  onDeleteSelectedFromCard: () => void;
  onUploadSingle: (relPath: string) => void;
}

export const FileGrid: React.FC<FileGridProps> = React.memo(({
  files,
  selectedRelPaths,
  selectedMissingLocalCount,
  selectedMissingCloudCount,
  selectedSafeToDeleteCount,
  isBusy,
  isExclusiveBusy,
  isCopying,
  isUploadingDrive,
  isDriveAuthenticated,
  isStagingMode = false,
  isCopyTargetOverlapping = false,
  onToggleSelect,
  onOpenLocal,
  onUploadSelectedToDrive,
  onCopySelectedToLocal,
  onDeleteSelectedFromCard,
  onUploadSingle,
}) => {
  const [columns, setColumns] = useState<number>(() =>
    typeof window !== 'undefined' ? computeGridColumns(window.innerWidth) : 6
  );
  const [scrollMargin, setScrollMargin] = useState<number>(0);
  const gridWrapperRef = useRef<HTMLDivElement>(null);

  const updateLayoutMetrics = useCallback(() => {
    setColumns(computeGridColumns(window.innerWidth));
    if (gridWrapperRef.current) {
      setScrollMargin(gridWrapperRef.current.getBoundingClientRect().top + window.scrollY);
    }
  }, []);

  useLayoutEffect(() => {
    updateLayoutMetrics();
  }, [updateLayoutMetrics, selectedRelPaths.size, files.length]);

  useEffect(() => {
    window.addEventListener('resize', updateLayoutMetrics);
    return () => window.removeEventListener('resize', updateLayoutMetrics);
  }, [updateLayoutMetrics]);

  const rowCount = Math.ceil(files.length / columns);

  // oxlint-disable-next-line react-hooks/incompatible-library, react/incompatible-library
  const rowVirtualizer = useWindowVirtualizer<HTMLDivElement>({
    count: rowCount,
    estimateSize: () => 228,
    overscan: 4,
    scrollMargin,
  });

  const measureRowRef = useCallback(
    (el: HTMLDivElement | null) => {
      rowVirtualizer.measureElement(el);
    },
    [rowVirtualizer]
  );

  useEffect(() => {
    rowVirtualizer.measure();
  }, [columns, rowVirtualizer]);

  if (files.length === 0) {
    return (
      <div className="bg-[#0b0b0c] border border-[#27272a] rounded p-12 text-center">
        <Folder className="w-10 h-10 text-[#52525b] mx-auto mb-3" />
        <h4 className="text-sm font-semibold text-[#ededed]">No Media Files Found</h4>
        <p className="text-xs text-[#8e8e98] mt-1 max-w-sm mx-auto">
          No files match your current filter or the source has not been scanned yet. Click &ldquo;Scan Source&rdquo; above to index.
        </p>
      </div>
    );
  }

  const copyBlockedByOverlap = isStagingMode && isCopyTargetOverlapping;
  const canBatchCopy = !copyBlockedByOverlap && !isExclusiveBusy && !isCopying && selectedMissingLocalCount > 0;
  const canBatchUpload = !isExclusiveBusy && isDriveAuthenticated && selectedMissingCloudCount > 0;
  const canBatchDelete = !isBusy && selectedSafeToDeleteCount > 0;
  const isSingleUploadDisabled = isExclusiveBusy || !isDriveAuthenticated;

  const virtualRows = rowVirtualizer.getVirtualItems();

  return (
    <div className="space-y-3">
      {/* Selection Batch Action Bar */}
      {selectedRelPaths.size > 0 && (
        <div className="flex flex-wrap items-center justify-between gap-3 px-3.5 py-2 rounded bg-[#0b0b0c] border border-[#27272a]">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs font-mono text-[#ededed] font-semibold bg-[#121214] px-2 py-0.5 rounded border border-[#3f3f46]">
              {selectedRelPaths.size} selected
            </span>

            <button
              type="button"
              onClick={onCopySelectedToLocal}
              disabled={!canBatchCopy}
              className={`flex items-center space-x-1.5 px-2.5 py-1 rounded text-xs font-semibold border transition-colors ${
                canBatchCopy
                  ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] border-[#60a5fa] cursor-pointer'
                  : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
              }`}
              title={
                copyBlockedByOverlap
                  ? 'Target local backup directory overlaps this folder — choose a separate backup drive in Settings'
                  : canBatchCopy
                  ? `Copy ${selectedMissingLocalCount} selected file(s) missing from Local Backup`
                  : isExclusiveBusy || isCopying
                  ? 'Another operation is currently running'
                  : '0 selected files need copying to Local Backup'
              }
            >
              <Copy className="w-3.5 h-3.5 text-[#60a5fa]" />
              <span>Copy to Local ({selectedMissingLocalCount})</span>
            </button>

            <button
              type="button"
              onClick={onUploadSelectedToDrive}
              disabled={!canBatchUpload}
              className={`flex items-center space-x-1.5 px-2.5 py-1 rounded text-xs font-semibold border transition-colors ${
                canBatchUpload
                  ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] border-[#a78bfa] cursor-pointer'
                  : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
              }`}
              title={
                !isDriveAuthenticated
                  ? 'Connect Google Drive in Settings to upload'
                  : canBatchUpload
                  ? `Upload ${selectedMissingCloudCount} selected file(s) to Google Drive`
                  : isExclusiveBusy
                  ? 'Another operation is currently running'
                  : '0 selected files need uploading to Google Drive'
              }
            >
              <UploadCloud className="w-3.5 h-3.5 text-[#a78bfa]" />
              <span>{isUploadingDrive ? 'Queue Drive' : 'Upload to Drive'} ({selectedMissingCloudCount})</span>
            </button>

            <button
              type="button"
              onClick={onDeleteSelectedFromCard}
              disabled={!canBatchDelete}
              className={`flex items-center space-x-1.5 px-2.5 py-1 rounded text-xs font-semibold border transition-colors ${
                canBatchDelete
                  ? 'bg-[#121214] hover:bg-[#1c1c1f] text-[#e5484d] border-[#e5484d]/60 hover:border-[#e5484d] cursor-pointer'
                  : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed opacity-55'
              }`}
              title={
                canBatchDelete
                  ? `Delete ${selectedSafeToDeleteCount} backed-up selected file(s) from ${isStagingMode ? 'local folder' : 'external source'}`
                  : isBusy
                  ? 'Another operation is currently running'
                  : '0 selected files are backed up and eligible to delete'
              }
            >
              <Trash2 className="w-3.5 h-3.5 text-[#e5484d]" />
              <span>Delete ({selectedSafeToDeleteCount})</span>
            </button>
          </div>
        </div>
      )}

      {/* Virtualized Responsive Media Cards Grid */}
      <div
        ref={gridWrapperRef}
        style={{
          height: `${rowVirtualizer.getTotalSize()}px`,
          width: '100%',
          position: 'relative',
        }}
      >
        {virtualRows.map((virtualRow) => {
          const startIndex = virtualRow.index * columns;
          const rowFiles = files.slice(startIndex, startIndex + columns);
          const offsetY = virtualRow.start - rowVirtualizer.options.scrollMargin;

          return (
            <div
              key={virtualRow.key}
              data-index={virtualRow.index}
              ref={measureRowRef}
              style={{
                position: 'absolute',
                top: 0,
                left: 0,
                width: '100%',
                transform: `translateY(${offsetY}px)`,
              }}
              className="pb-3"
            >
              <div
                className="grid gap-3"
                style={{
                  gridTemplateColumns: `repeat(${columns}, minmax(0, 1fr))`,
                }}
              >
                {rowFiles.map((file) => (
                  <FileGridCard
                    key={file.id !== undefined ? `${file.id}:${file.rel_path}` : file.rel_path}
                    file={file}
                    isSelected={selectedRelPaths.has(file.rel_path)}
                    isUploadDisabled={isSingleUploadDisabled}
                    onToggleSelect={onToggleSelect}
                    onOpenLocal={onOpenLocal}
                    onUploadSingle={onUploadSingle}
                  />
                ))}
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
});
FileGrid.displayName = 'FileGrid';
