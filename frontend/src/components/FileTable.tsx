import React, { useLayoutEffect, useEffect, useRef, useState, useCallback } from 'react';
import { useWindowVirtualizer } from '@tanstack/react-virtual';
import {
  CheckCircle2,
  HardDrive,
  Cloud,
  AlertCircle,
  ExternalLink,
  Film,
  Camera,
  Image as ImageIcon,
  Volume2,
  Copy,
  Folder,
} from 'lucide-react';
import type { CardFile, OverallStatus } from '../types';
import { formatBytes, getStatusBadgeConfig } from '../utils/formatters';
import { isAudioExtension, isRawExtension, isVideoExtension } from '../constants';

function isSafeHttpUrl(url?: string | null): url is string {
  if (!url) return false;
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' || parsed.protocol === 'http:';
  } catch {
    return false;
  }
}

function renderMediaIcon(ext: string) {
  if (isVideoExtension(ext)) {
    return <Film className="w-4 h-4 text-rose-400" />;
  }
  if (isAudioExtension(ext)) {
    return <Volume2 className="w-4 h-4 text-amber-400" />;
  }
  if (isRawExtension(ext)) {
    return <Camera className="w-4 h-4 text-cyan-400" />;
  }
  return <ImageIcon className="w-4 h-4 text-emerald-400" />;
}

interface FileTableRowProps {
  file: CardFile;
  isSelected: boolean;
  isExclusiveBusy: boolean;
  isCopying: boolean;
  isUploadingDrive: boolean;
  isDriveAuthenticated: boolean;
  copyBlockedByOverlap: boolean;
  virtualIndex: number;
  measureRef: (el: HTMLTableRowElement | null) => void;
  onToggleSelect: (relPath: string) => void;
  onCopySingle: (relPath: string) => void;
  onUploadSingle: (relPath: string) => void;
}

const FileTableRow: React.FC<FileTableRowProps> = React.memo(({
  file,
  isSelected,
  isExclusiveBusy,
  isCopying,
  isUploadingDrive,
  isDriveAuthenticated,
  copyBlockedByOverlap,
  virtualIndex,
  measureRef,
  onToggleSelect,
  onCopySingle,
  onUploadSingle,
}) => {
  const localMatched = file.local_status === 'MATCHED';
  const cloudMatched = file.gdrive_status === 'MATCHED';
  const verifiedOverallStatus: OverallStatus =
    localMatched && cloudMatched
      ? 'FULLY_BACKED_UP'
      : localMatched
      ? 'LOCAL_ONLY'
      : cloudMatched
      ? 'CLOUD_ONLY'
      : 'NEW';
  const statusCfg = getStatusBadgeConfig(verifiedOverallStatus);
  const safeDriveUrl = cloudMatched && isSafeHttpUrl(file.gdrive_link) ? file.gdrive_link : null;
  const uploadDisabled = isExclusiveBusy || !isDriveAuthenticated;
  const copyDisabled = copyBlockedByOverlap || isExclusiveBusy || isCopying;

  return (
    <tr
      ref={measureRef}
      data-index={virtualIndex}
      className={`hover:bg-[#1c1c1f] transition-colors ${
        isSelected ? 'bg-[#121214]' : 'bg-[#0b0b0c]'
      }`}
    >
      {/* Select Checkbox */}
      <td className="py-2.5 px-4">
        <input
          type="checkbox"
          checked={isSelected}
          onChange={() => onToggleSelect(file.rel_path)}
          aria-label={`Select ${file.filename}`}
          className="w-4 h-4 rounded bg-[#121214] border-[#3f3f46] text-[#ededed] focus:ring-[#ededed] cursor-pointer"
        />
      </td>

      {/* Filename */}
      <td className="py-2.5 px-4">
        <div className="flex items-center space-x-2.5">
          <div className="p-1.5 rounded bg-[#121214] border border-[#27272a]">
            {renderMediaIcon(file.extension)}
          </div>
          <div>
            <div className="font-medium text-[#ededed] flex items-center space-x-2">
              <span>{file.filename}</span>
              <span className="text-[10px] uppercase font-mono px-1.5 py-0.5 rounded bg-[#121214] text-[#8e8e98] border border-[#27272a]">
                {file.extension.replace('.', '')}
              </span>
            </div>
            <p className="text-[11px] text-[#71717a] font-mono truncate max-w-xs" title={file.rel_path}>
              {file.rel_path}
            </p>
          </div>
        </div>
      </td>

      {/* Size */}
      <td className="py-2.5 px-4 font-mono text-[#ededed] font-medium">
        {formatBytes(file.file_size)}
      </td>

      {/* Capture Date */}
      <td className="py-2.5 px-4 text-[#8e8e98] font-mono text-[11px]">
        {file.capture_date || 'N/A'}
      </td>

      {/* Local Status */}
      <td className="py-2.5 px-4">
        {localMatched ? (
          <div
            title={file.local_path ? `Local Disk Path: ${file.local_path}` : 'Backed up on local disk'}
            className="inline-flex items-center space-x-1.5 px-2.5 py-0.5 rounded text-[11px] font-medium bg-[#121214] text-[#60a5fa] border border-[#27272a]"
          >
            <HardDrive className="w-3.5 h-3.5" />
            <span>Backed Up</span>
          </div>
        ) : (
          <span className="inline-flex items-center space-x-1.5 px-2.5 py-0.5 rounded text-[11px] font-medium bg-[#121214] text-[#71717a] border border-[#27272a]">
            <AlertCircle className="w-3.5 h-3.5 text-[#71717a]" />
            <span>Missing</span>
          </span>
        )}
      </td>

      {/* Google Drive Status */}
      <td className="py-2.5 px-4">
        {cloudMatched ? (
          safeDriveUrl ? (
            <a
              href={safeDriveUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center space-x-1.5 px-2.5 py-0.5 rounded text-[11px] font-medium bg-[#121214] text-[#a78bfa] border border-[#27272a] hover:border-[#a78bfa] transition-colors"
            >
              <Cloud className="w-3.5 h-3.5" />
              <span>In Drive</span>
              <ExternalLink className="w-3 h-3 ml-0.5" />
            </a>
          ) : (
            <span className="inline-flex items-center space-x-1.5 px-2.5 py-0.5 rounded text-[11px] font-medium bg-[#121214] text-[#a78bfa] border border-[#27272a]">
              <Cloud className="w-3.5 h-3.5" />
              <span>In Drive</span>
            </span>
          )
        ) : (
          <span className="inline-flex items-center space-x-1.5 px-2.5 py-0.5 rounded text-[11px] font-medium bg-[#121214] text-[#71717a] border border-[#27272a]">
            <AlertCircle className="w-3.5 h-3.5 text-[#71717a]" />
            <span>Not In Drive</span>
          </span>
        )}
      </td>

      {/* Overall Status Badge */}
      <td className="py-2.5 px-4">
        <span
          className={`inline-flex items-center space-x-1.5 px-2.5 py-0.5 rounded text-[11px] font-semibold border ${statusCfg.bg} ${statusCfg.text} ${statusCfg.border}`}
        >
          <span className={`w-1.5 h-1.5 rounded-full ${statusCfg.dot}`} />
          <span>{statusCfg.label}</span>
        </span>
      </td>

      {/* Row Actions */}
      <td className="py-2.5 px-4 text-right">
        <div className="flex items-center justify-end space-x-1.5">
          {!cloudMatched && (
            <button
              type="button"
              disabled={uploadDisabled}
              aria-label={`Upload ${file.filename} to Google Drive`}
              onClick={() => onUploadSingle(file.rel_path)}
              title={
                !isDriveAuthenticated
                  ? 'Connect Google Drive in Settings to upload'
                  : isExclusiveBusy
                  ? 'Upload unavailable while another operation is running'
                  : isUploadingDrive
                  ? 'Queue this file to upload to Google Drive'
                  : 'Upload this file to Google Drive'
              }
              className="p-1.5 rounded bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] border border-[#27272a] hover:border-[#a78bfa] transition-colors flex items-center space-x-1 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
            >
              <Cloud className="w-3.5 h-3.5 text-[#a78bfa]" />
              <span className="text-[10px] hidden sm:inline">
                {isUploadingDrive ? 'Queue' : 'Upload'}
              </span>
            </button>
          )}
          {!localMatched && (
            <button
              type="button"
              disabled={copyDisabled}
              aria-label={`Copy ${file.filename} to Local Backup`}
              onClick={() => onCopySingle(file.rel_path)}
              title={
                copyBlockedByOverlap
                  ? 'Target local backup directory overlaps this folder — choose a separate backup drive in Settings'
                  : isExclusiveBusy || isCopying
                  ? 'Copy unavailable while another operation is running'
                  : 'Copy this file to Local Backup'
              }
              className="p-1.5 rounded bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] border border-[#27272a] hover:border-[#60a5fa] transition-colors flex items-center space-x-1 disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
            >
              <Copy className="w-3.5 h-3.5 text-[#60a5fa]" />
              <span className="text-[10px] hidden sm:inline">
                {isCopying ? 'Copying...' : 'Copy'}
              </span>
            </button>
          )}
          {verifiedOverallStatus === 'FULLY_BACKED_UP' && (
            <span title="Safe on Local & Cloud" className="text-[#4cc38a] p-1">
              <CheckCircle2 className="w-4 h-4" />
            </span>
          )}
        </div>
      </td>
    </tr>
  );
});
FileTableRow.displayName = 'FileTableRow';

interface FileTableProps {
  files: CardFile[];
  selectedRelPaths: Set<string>;
  isBusy?: boolean;
  isExclusiveBusy: boolean;
  isCopying: boolean;
  isUploadingDrive: boolean;
  isDriveAuthenticated?: boolean;
  isStagingMode?: boolean;
  isCopyTargetOverlapping?: boolean;
  onToggleSelect: (relPath: string) => void;
  onSelectAll: (all: boolean) => void;
  onCopySingle: (relPath: string) => void;
  onUploadSingle: (relPath: string) => void;
}

export const FileTable: React.FC<FileTableProps> = React.memo(({
  files,
  selectedRelPaths,
  isExclusiveBusy,
  isCopying,
  isUploadingDrive,
  isDriveAuthenticated = true,
  isStagingMode = false,
  isCopyTargetOverlapping = false,
  onToggleSelect,
  onSelectAll,
  onCopySingle,
  onUploadSingle,
}) => {
  const copyBlockedByOverlap = isStagingMode && isCopyTargetOverlapping;
  const tbodyRef = useRef<HTMLTableSectionElement>(null);
  const [scrollMargin, setScrollMargin] = useState<number>(0);

  const updateOffset = useCallback(() => {
    if (tbodyRef.current) {
      setScrollMargin(tbodyRef.current.getBoundingClientRect().top + window.scrollY);
    }
  }, []);

  useLayoutEffect(() => {
    updateOffset();
  }, [updateOffset, files.length]);

  useEffect(() => {
    window.addEventListener('resize', updateOffset);
    return () => window.removeEventListener('resize', updateOffset);
  }, [updateOffset]);

  // oxlint-disable-next-line react-hooks/incompatible-library, react/incompatible-library
  const rowVirtualizer = useWindowVirtualizer<HTMLTableRowElement>({
    count: files.length,
    estimateSize: () => 58,
    overscan: 10,
    scrollMargin,
  });

  const measureRowRef = useCallback(
    (el: HTMLTableRowElement | null) => {
      rowVirtualizer.measureElement(el);
    },
    [rowVirtualizer]
  );

  const allSelected = files.length > 0 && files.every((f) => selectedRelPaths.has(f.rel_path));
  const someSelected = !allSelected && files.some((f) => selectedRelPaths.has(f.rel_path));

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

  const virtualRows = rowVirtualizer.getVirtualItems();
  const totalSize = rowVirtualizer.getTotalSize();
  const margin = rowVirtualizer.options.scrollMargin;
  const paddingTop =
    virtualRows.length > 0 ? Math.max(0, virtualRows[0].start - margin) : 0;
  const paddingBottom =
    virtualRows.length > 0
      ? Math.max(0, totalSize - (virtualRows[virtualRows.length - 1].end - margin))
      : 0;

  return (
    <div className="bg-[#0b0b0c] border border-[#27272a] rounded overflow-hidden">
      <div className="overflow-x-auto">
        <table className="w-full text-left border-collapse text-xs">
          <thead>
            <tr className="border-b border-[#27272a] bg-[#121214] text-[#8e8e98] font-semibold uppercase text-[10px] tracking-wider">
              <th className="py-2.5 px-4 w-10">
                <input
                  type="checkbox"
                  checked={allSelected}
                  ref={(input) => {
                    if (input) input.indeterminate = someSelected;
                  }}
                  onChange={(e) => onSelectAll(e.target.checked)}
                  aria-label="Select all visible files"
                  className="w-4 h-4 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#ededed] focus:ring-[#ededed] cursor-pointer"
                />
              </th>
              <th className="py-2.5 px-4">Filename</th>
              <th className="py-2.5 px-4">File Size</th>
              <th className="py-2.5 px-4">Capture Date</th>
              <th className="py-2.5 px-4">Local Backup</th>
              <th className="py-2.5 px-4">Google Drive</th>
              <th className="py-2.5 px-4">Overall Status</th>
              <th className="py-2.5 px-4 text-right">Action</th>
            </tr>
          </thead>
          <tbody ref={tbodyRef} className="divide-y divide-[#18181b]">
            {paddingTop > 0 && (
              <tr aria-hidden="true">
                <td colSpan={8} style={{ height: `${paddingTop}px`, padding: 0, border: 0 }} />
              </tr>
            )}
            {virtualRows.map((virtualRow) => {
              const file = files[virtualRow.index];
              if (!file) return null;
              return (
                <FileTableRow
                  key={file.id !== undefined ? `${file.id}:${file.rel_path}` : file.rel_path}
                  file={file}
                  isSelected={selectedRelPaths.has(file.rel_path)}
                  isExclusiveBusy={isExclusiveBusy}
                  isCopying={isCopying}
                  isUploadingDrive={isUploadingDrive}
                  isDriveAuthenticated={isDriveAuthenticated}
                  copyBlockedByOverlap={copyBlockedByOverlap}
                  virtualIndex={virtualRow.index}
                  measureRef={measureRowRef}
                  onToggleSelect={onToggleSelect}
                  onCopySingle={onCopySingle}
                  onUploadSingle={onUploadSingle}
                />
              );
            })}
            {paddingBottom > 0 && (
              <tr aria-hidden="true">
                <td colSpan={8} style={{ height: `${paddingBottom}px`, padding: 0, border: 0 }} />
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
});
FileTable.displayName = 'FileTable';
