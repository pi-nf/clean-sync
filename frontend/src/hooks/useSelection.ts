import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import type { CardFile, SourceMode } from '../types';
import {
  isBackedUpAnywhere,
  isCloudOnly,
  isFullyBackedUp,
  isLocalOnly,
  needsCloudUpload,
  needsLocalCopy,
} from '../utils/fileFilters';

const EMPTY_STRING_SET = new Set<string>();

interface ScopedSelection {
  cardPath: string;
  paths: Set<string>;
}

export interface SelectionState {
  selectedRelPaths: Set<string>;
  selectedCount: number;
  backedUpSelectedFiles: CardFile[];
  fullyBackedUpFiles: CardFile[];
  cloudOnlyFiles: CardFile[];
  selectedCloudOnlyFiles: CardFile[];
  localOnlyFiles: CardFile[];
  selectedLocalOnlyFiles: CardFile[];
  defaultDeleteFiles: CardFile[];
  candidateFilesToDelete: CardFile[];
  selectedMissingLocalFiles: CardFile[];
  selectedMissingCloudFiles: CardFile[];
  toggleSelect: (relPath: string) => void;
  selectAll: (targetFiles: CardFile[], select: boolean) => void;
  selectAllBackedUp: (targetFiles: CardFile[]) => void;
  clearSelection: () => void;
  pruneSelectionToFiles: (nextFiles: CardFile[]) => void;
  resetSelectionForCard: (nextCardPath: string) => void;
}

/**
 * Manages card/folder file selection lifecycle:
 * - Clears selection completely whenever `activeCardPath` changes (F4).
 * - Prunes stale entries whenever `files` updates (F4).
 * - On external camera cards (`card`), default deletion targets `FULLY_BACKED_UP` files only.
 * - On local storage folders (`staging`), default deletion targets files backed up independently
 *   outside the folder (`isBackedUpAnywhere`), subject to explicit modal confirmations.
 */
export function useSelection(
  files: CardFile[],
  activeCardPath: string,
  sourceMode: SourceMode = 'card',
  visibleFiles: CardFile[] = files
): SelectionState {
  const [scoped, setScoped] = useState<ScopedSelection>(() => ({
    cardPath: activeCardPath,
    paths: EMPTY_STRING_SET,
  }));

  const activeCardRef = useRef<string>(activeCardPath);
  useEffect(() => {
    activeCardRef.current = activeCardPath;
  }, [activeCardPath]);

  // Scope valid selection paths strictly to the currently visible/filtered files so hidden files never stay targeted
  const validFilePathsSet = useMemo(
    () => new Set(visibleFiles.map((f) => f.rel_path)),
    [visibleFiles]
  );
  const validFilePathsRef = useRef<Set<string>>(validFilePathsSet);
  useEffect(() => {
    validFilePathsRef.current = validFilePathsSet;
  }, [validFilePathsSet]);

  // Derived, card-scoped and visible-file-pruned selection set
  const selectedRelPaths = useMemo<Set<string>>(() => {
    if (scoped.cardPath !== activeCardPath || scoped.paths.size === 0) {
      return EMPTY_STRING_SET;
    }
    let allValid = true;
    for (const rel of scoped.paths) {
      if (!validFilePathsSet.has(rel)) {
        allValid = false;
        break;
      }
    }
    if (allValid) return scoped.paths;
    const pruned = new Set<string>();
    for (const rel of scoped.paths) {
      if (validFilePathsSet.has(rel)) {
        pruned.add(rel);
      }
    }
    return pruned.size === 0 ? EMPTY_STRING_SET : pruned;
  }, [activeCardPath, scoped, validFilePathsSet]);

  const resetSelectionForCard = useCallback((nextCardPath: string) => {
    setScoped((prev) =>
      prev.cardPath === nextCardPath && prev.paths.size === 0
        ? prev
        : { cardPath: nextCardPath, paths: EMPTY_STRING_SET }
    );
  }, []);

  const pruneSelectionToFiles = useCallback((nextFiles: CardFile[]) => {
    setScoped((prev) => {
      if (prev.paths.size === 0) return prev;
      const valid = new Set(nextFiles.map((f) => f.rel_path));
      let removedAny = false;
      const kept = new Set<string>();
      for (const rel of prev.paths) {
        if (valid.has(rel)) {
          kept.add(rel);
        } else {
          removedAny = true;
        }
      }
      if (!removedAny) return prev;
      return {
        cardPath: prev.cardPath,
        paths: kept.size === 0 ? EMPTY_STRING_SET : kept,
      };
    });
  }, []);

  const toggleSelect = useCallback((relPath: string) => {
    const curCard = activeCardRef.current;
    const valid = validFilePathsRef.current;
    setScoped((prev) => {
      const base = prev.cardPath === curCard ? prev.paths : EMPTY_STRING_SET;
      const next = new Set<string>();
      for (const p of base) {
        if (valid.has(p)) next.add(p);
      }
      if (next.has(relPath)) {
        next.delete(relPath);
      } else if (valid.has(relPath)) {
        next.add(relPath);
      }
      return {
        cardPath: curCard,
        paths: next.size === 0 ? EMPTY_STRING_SET : next,
      };
    });
  }, []);

  const selectAll = useCallback((targetFiles: CardFile[], select: boolean) => {
    const curCard = activeCardRef.current;
    const valid = validFilePathsRef.current;
    if (select && targetFiles.length > 0) {
      const next = new Set<string>();
      for (const f of targetFiles) {
        if (valid.has(f.rel_path)) {
          next.add(f.rel_path);
        }
      }
      setScoped({
        cardPath: curCard,
        paths: next.size > 0 ? next : EMPTY_STRING_SET,
      });
    } else {
      setScoped((prev) =>
        prev.cardPath === curCard && prev.paths.size === 0
          ? prev
          : { cardPath: curCard, paths: EMPTY_STRING_SET }
      );
    }
  }, []);

  const selectAllBackedUp = useCallback((targetFiles: CardFile[]) => {
    const curCard = activeCardRef.current;
    const valid = validFilePathsRef.current;
    const backedUpPaths = targetFiles
      .filter((f) => valid.has(f.rel_path) && isBackedUpAnywhere(f))
      .map((f) => f.rel_path);
    setScoped({
      cardPath: curCard,
      paths: backedUpPaths.length > 0 ? new Set(backedUpPaths) : EMPTY_STRING_SET,
    });
  }, []);

  const clearSelection = useCallback(() => {
    const curCard = activeCardRef.current;
    setScoped((prev) =>
      prev.cardPath === curCard && prev.paths.size === 0
        ? prev
        : { cardPath: curCard, paths: EMPTY_STRING_SET }
    );
  }, []);

  const fullyBackedUpFiles = useMemo(() => files.filter(isFullyBackedUp), [files]);

  const cloudOnlyFiles = useMemo(() => files.filter(isCloudOnly), [files]);

  const localOnlyFiles = useMemo(() => files.filter(isLocalOnly), [files]);

  const defaultDeleteFiles = useMemo(
    () => (sourceMode === 'staging' ? files.filter(isBackedUpAnywhere) : fullyBackedUpFiles),
    [files, fullyBackedUpFiles, sourceMode]
  );

  const backedUpSelectedFiles = useMemo(() => {
    if (selectedRelPaths.size === 0) return [];
    return visibleFiles.filter((f) => selectedRelPaths.has(f.rel_path) && isBackedUpAnywhere(f));
  }, [selectedRelPaths, visibleFiles]);

  const selectedCloudOnlyFiles = useMemo(() => {
    if (selectedRelPaths.size === 0) return [];
    return visibleFiles.filter((f) => selectedRelPaths.has(f.rel_path) && isCloudOnly(f));
  }, [selectedRelPaths, visibleFiles]);

  const selectedLocalOnlyFiles = useMemo(() => {
    if (selectedRelPaths.size === 0) return [];
    return visibleFiles.filter((f) => selectedRelPaths.has(f.rel_path) && isLocalOnly(f));
  }, [selectedRelPaths, visibleFiles]);

  const candidateFilesToDelete = useMemo(() => {
    if (selectedRelPaths.size > 0) {
      return backedUpSelectedFiles;
    }
    return defaultDeleteFiles;
  }, [selectedRelPaths.size, backedUpSelectedFiles, defaultDeleteFiles]);

  const selectedMissingLocalFiles = useMemo(() => {
    if (selectedRelPaths.size === 0) return [];
    return visibleFiles.filter((f) => selectedRelPaths.has(f.rel_path) && needsLocalCopy(f));
  }, [selectedRelPaths, visibleFiles]);

  const selectedMissingCloudFiles = useMemo(() => {
    if (selectedRelPaths.size === 0) return [];
    return visibleFiles.filter((f) => selectedRelPaths.has(f.rel_path) && needsCloudUpload(f));
  }, [selectedRelPaths, visibleFiles]);

  return {
    selectedRelPaths,
    selectedCount: selectedRelPaths.size,
    backedUpSelectedFiles,
    fullyBackedUpFiles,
    cloudOnlyFiles,
    selectedCloudOnlyFiles,
    localOnlyFiles,
    selectedLocalOnlyFiles,
    defaultDeleteFiles,
    candidateFilesToDelete,
    selectedMissingLocalFiles,
    selectedMissingCloudFiles,
    toggleSelect,
    selectAll,
    selectAllBackedUp,
    clearSelection,
    pruneSelectionToFiles,
    resetSelectionForCard,
  };
}
