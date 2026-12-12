import type { MatchingStrictness, OverallStatus } from '../types';

/**
 * Safely formats byte counts into human-readable units.
 * Handles 0, negative, NaN, Infinity, sub-byte, and out-of-range byte values by clamping the unit index.
 */
export function formatBytes(bytes: number, decimals = 1): string {
  if (!Number.isFinite(bytes) || Number.isNaN(bytes) || bytes <= 0) {
    return '0 B';
  }
  const k = 1024;
  const dm = decimals < 0 ? 0 : Math.floor(decimals);
  const sizes = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'] as const;
  const rawIndex = Math.floor(Math.log(bytes) / Math.log(k));
  const clampedIndex = Math.min(sizes.length - 1, Math.max(0, rawIndex));
  const scaled = bytes / Math.pow(k, clampedIndex);
  return `${parseFloat(scaled.toFixed(dm))} ${sizes[clampedIndex]}`;
}

export function formatMatchingModeLabel(mode: MatchingStrictness): string {
  switch (mode) {
    case 'md5':
      return 'MD5 Checksum';
    case 'filename_and_size':
      return 'Filename + Size';
    case 'filename_only':
    default:
      return 'Filename Only';
  }
}

export function getStatusBadgeConfig(status: OverallStatus) {
  switch (status) {
    case 'FULLY_BACKED_UP':
      return {
        label: 'Fully Backed Up',
        bg: 'bg-[#121214]',
        text: 'text-[#4cc38a]',
        border: 'border-[#27272a]',
        dot: 'bg-[#4cc38a]',
        description: 'Safe on Local and Google Drive',
      };
    case 'LOCAL_ONLY':
      return {
        label: 'Local Only',
        bg: 'bg-[#121214]',
        text: 'text-[#60a5fa]',
        border: 'border-[#27272a]',
        dot: 'bg-[#60a5fa]',
        description: 'Saved on Local Disk, missing from Drive',
      };
    case 'CLOUD_ONLY':
      return {
        label: 'Cloud Only',
        bg: 'bg-[#121214]',
        text: 'text-[#a78bfa]',
        border: 'border-[#27272a]',
        dot: 'bg-[#a78bfa]',
        description: 'Uploaded to Drive, missing locally',
      };
    case 'NEW':
    default:
      return {
        label: 'Not Uploaded',
        bg: 'bg-[#121214]',
        text: 'text-[#d9a036]',
        border: 'border-[#27272a]',
        dot: 'bg-[#d9a036]',
        description: 'Missing from both Local and Cloud',
      };
  }
}
