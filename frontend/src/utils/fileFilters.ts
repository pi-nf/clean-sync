import type { CardFile } from '../types';
import {
  isAudioExtension,
  isHeifExtension,
  isImageExtension,
  isJpgExtension,
  isRawExtension,
  isVideoExtension,
} from '../constants';

export interface TabFilterCounts {
  all: number;
  newNeedsOffload: number;
  missingCloud: number;
  missingLocal: number;
  safeToFormat: number;
}

/**
 * True if the file is matched on Local Backup Storage.
 * Derived strictly from `local_status` so stale `overall_status` cannot mask a missing copy.
 */
export function isLocalBackedUp(file: CardFile): boolean {
  return file.local_status === 'MATCHED';
}

/**
 * True if the file is matched on Google Drive.
 * Derived strictly from `gdrive_status` so stale `overall_status` cannot mask a missing copy.
 */
export function isCloudBackedUp(file: CardFile): boolean {
  return file.gdrive_status === 'MATCHED';
}

/**
 * True ONLY when backed up in BOTH Local Backup Storage AND Google Drive.
 */
export function isFullyBackedUp(file: CardFile): boolean {
  return isLocalBackedUp(file) && isCloudBackedUp(file);
}

/**
 * Single shared "is backed up" helper: true if matched in at least one destination (Local or Cloud).
 */
export function isBackedUpAnywhere(file: CardFile): boolean {
  return isLocalBackedUp(file) || isCloudBackedUp(file);
}

/**
 * True ONLY when backed up in Google Drive and NOT matched in Local Backup Storage.
 */
export function isCloudOnly(file: CardFile): boolean {
  return !isLocalBackedUp(file) && isCloudBackedUp(file);
}

/**
 * True ONLY when backed up in Local Backup Storage and NOT matched in Google Drive.
 */
export function isLocalOnly(file: CardFile): boolean {
  return isLocalBackedUp(file) && !isCloudBackedUp(file);
}

export function needsLocalCopy(file: CardFile): boolean {
  return !isLocalBackedUp(file);
}

export function needsCloudUpload(file: CardFile): boolean {
  return !isCloudBackedUp(file);
}

export function computeTabCounts(files: CardFile[]): TabFilterCounts {
  let newNeedsOffload = 0;
  let missingCloud = 0;
  let missingLocal = 0;
  let safeToFormat = 0;

  for (const f of files) {
    if (!isBackedUpAnywhere(f)) newNeedsOffload += 1;
    if (!isCloudBackedUp(f)) missingCloud += 1;
    if (!isLocalBackedUp(f)) missingLocal += 1;
    if (isFullyBackedUp(f)) safeToFormat += 1;
  }

  return {
    all: files.length,
    newNeedsOffload,
    missingCloud,
    missingLocal,
    safeToFormat,
  };
}

export function filterCardFiles(
  files: CardFile[],
  currentFilter: string,
  searchQuery: string,
  selectedExt: string
): CardFile[] {
  const query = searchQuery.trim().toLowerCase();

  return files.filter((f) => {
    // 1. Tab status filter
    if (currentFilter === 'NEW') {
      if (isBackedUpAnywhere(f)) return false;
    } else if (currentFilter === 'MISSING_CLOUD') {
      if (isCloudBackedUp(f)) return false;
    } else if (currentFilter === 'MISSING_LOCAL') {
      if (isLocalBackedUp(f)) return false;
    } else if (currentFilter === 'SAFE_TO_FORMAT') {
      if (!isFullyBackedUp(f)) return false;
    } else if (currentFilter === 'LOCAL_ONLY') {
      if (!isLocalOnly(f)) return false;
    } else if (currentFilter === 'CLOUD_ONLY') {
      if (!isCloudOnly(f)) return false;
    }

    // 2. Search query filter
    if (query) {
      const filename = (f.filename || '').toLowerCase();
      const relPath = (f.rel_path || '').toLowerCase();
      const extWithDot = (f.extension || '').toLowerCase();
      const extNoDot = extWithDot.replace('.', '');
      const captureDate = (f.capture_date || '').toLowerCase();
      if (
        !filename.includes(query) &&
        !relPath.includes(query) &&
        !extNoDot.includes(query) &&
        !extWithDot.includes(query) &&
        !captureDate.includes(query)
      ) {
        return false;
      }
    }

    // 3. Shared extension category filter
    if (selectedExt === 'RAW') {
      if (!isRawExtension(f.extension)) return false;
    } else if (selectedExt === 'VIDEO') {
      if (!isVideoExtension(f.extension)) return false;
    } else if (selectedExt === 'AUDIO') {
      if (!isAudioExtension(f.extension)) return false;
    } else if (selectedExt === 'JPG') {
      if (!isJpgExtension(f.extension)) return false;
    } else if (selectedExt === 'HEIF') {
      if (!isHeifExtension(f.extension)) return false;
    } else if (selectedExt === 'IMAGE') {
      if (!isImageExtension(f.extension)) return false;
    }

    return true;
  });
}
