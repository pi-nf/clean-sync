import { useState, useEffect, useCallback, useMemo, useRef } from 'react';
import { HardDrive, FolderOpen, Plus, X, Zap, Power } from 'lucide-react';
import { Header } from './components/Header';
import { StorageDonutHero } from './components/StorageDonutHero';
import { ActionBar } from './components/ActionBar';
import { FilterTabs } from './components/FilterTabs';
import { FileGrid } from './components/FileGrid';
import { FileTable } from './components/FileTable';
import { DeleteConfirmModal } from './components/DeleteConfirmModal';
import { LowSpaceConfirmModal, type PendingLowSpaceCopy } from './components/LowSpaceConfirmModal';
import { ProgressBar } from './components/ProgressBar';
import { SettingsModal } from './components/SettingsModal';
import { LogDrawer } from './components/LogDrawer';
import { ToastContainer } from './components/ToastContainer';
import { sameNormalizedPath, useCardData } from './hooks/useCardData';
import { useSelection } from './hooks/useSelection';
import { computeTabCounts, filterCardFiles, needsLocalCopy } from './utils/fileFilters';
import type { CardFile, FrozenDeleteSnapshot, SourceMode } from './types';

interface PendingLowSpaceState {
  modal: PendingLowSpaceCopy;
  cardPath: string;
  sourceMode: SourceMode;
  candidateFiles: CardFile[];
  isSelectionScoped: boolean;
}

export function App() {
  const [currentFilter, setCurrentFilter] = useState<string>('ALL');
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [selectedExt, setSelectedExt] = useState<string>('ALL');
  const [viewMode, setViewMode] = useState<'grid' | 'table'>('grid');

  const [isSettingsOpen, setIsSettingsOpen] = useState<boolean>(false);
  const [isLogsOpen, setIsLogsOpen] = useState<boolean>(false);
  const [frozenDeleteSnapshot, setFrozenDeleteSnapshot] = useState<FrozenDeleteSnapshot | null>(null);
  const [pendingLowSpaceState, setPendingLowSpaceState] = useState<PendingLowSpaceState | null>(null);
  const deleteSnapshotCounterRef = useRef<number>(0);
  const lowSpaceCheckInFlightRef = useRef<boolean>(false);

  const selectionBridgeRef = useRef<{
    pruneSelectionToFiles: (nextFiles: CardFile[]) => void;
    resetSelectionForCard: (nextCardPath: string) => void;
  } | null>(null);

  const isDeletingRef = useRef<boolean>(false);

  const closeDeleteModal = useCallback(() => {
    setFrozenDeleteSnapshot(null);
  }, []);

  const handleCardPathChanged = useCallback((nextCardPath: string) => {
    selectionBridgeRef.current?.resetSelectionForCard(nextCardPath);
    if (!isDeletingRef.current) {
      setFrozenDeleteSnapshot(null);
    }
    setPendingLowSpaceState(null);
  }, []);

  const handleFilesUpdated = useCallback((nextFiles: CardFile[]) => {
    selectionBridgeRef.current?.pruneSelectionToFiles(nextFiles);
    if (!isDeletingRef.current) {
      setFrozenDeleteSnapshot((prev) => {
        if (!prev) return prev;
        const currentByRel = new Map<string, CardFile>();
        for (const f of nextFiles) {
          currentByRel.set(f.rel_path.toLowerCase(), f);
        }
        const stillValid = prev.files.every((snapFile) => {
          const cur = currentByRel.get(snapFile.rel_path.toLowerCase());
          return (
            cur !== undefined &&
            cur.file_size === snapFile.file_size &&
            cur.local_status === snapFile.local_status &&
            cur.gdrive_status === snapFile.gdrive_status &&
            cur.overall_status === snapFile.overall_status
          );
        });
        return stillValid ? prev : null;
      });
    }
  }, []);

  const {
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
  } = useCardData({
    onDeleteJobSettled: closeDeleteModal,
    onCardPathChanged: handleCardPathChanged,
    onFilesUpdated: handleFilesUpdated,
  });

  const activeSourceRef = useRef<{ cardPath: string; sourceMode: SourceMode; isMounted: boolean }>({
    cardPath: activeCardPath,
    sourceMode,
    isMounted,
  });
  useEffect(() => {
    activeSourceRef.current = { cardPath: activeCardPath, sourceMode, isMounted };
  }, [activeCardPath, isMounted, sourceMode]);

  useEffect(() => {
    isDeletingRef.current = isDeleting;
  }, [isDeleting]);

  const filteredFiles = useMemo(
    () => filterCardFiles(files, currentFilter, searchQuery, selectedExt),
    [files, currentFilter, searchQuery, selectedExt]
  );

  const {
    selectedRelPaths,
    selectedCount,
    backedUpSelectedFiles,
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
    clearSelection,
    pruneSelectionToFiles,
    resetSelectionForCard,
  } = useSelection(files, activeCardPath, sourceMode, filteredFiles);

  useEffect(() => {
    selectionBridgeRef.current = {
      pruneSelectionToFiles,
      resetSelectionForCard,
    };
  }, [pruneSelectionToFiles, resetSelectionForCard]);

  // Permanently prune hidden items whenever filter/search/format changes
  useEffect(() => {
    pruneSelectionToFiles(filteredFiles);
  }, [filteredFiles, pruneSelectionToFiles]);

  // Render-time guard ensuring DeleteConfirmModal never renders stale snapshot metadata
  const activeDeleteSnapshot = useMemo<FrozenDeleteSnapshot | null>(() => {
    if (!frozenDeleteSnapshot) return null;
    if (isDeleting) return frozenDeleteSnapshot;
    if (
      !isMounted ||
      !activeCardPath ||
      !sameNormalizedPath(frozenDeleteSnapshot.cardPath, activeCardPath) ||
      frozenDeleteSnapshot.sourceMode !== sourceMode ||
      frozenDeleteSnapshot.matchingStrictness !== matchingStrictness
    ) {
      return null;
    }
    return frozenDeleteSnapshot;
  }, [activeCardPath, frozenDeleteSnapshot, isDeleting, isMounted, matchingStrictness, sourceMode]);

  // Render-time guard ensuring LowSpaceConfirmModal never renders for a stale source
  const activeLowSpaceState = useMemo<PendingLowSpaceState | null>(() => {
    if (!pendingLowSpaceState) return null;
    if (isCopying) return pendingLowSpaceState;
    if (
      !isMounted ||
      !activeCardPath ||
      !sameNormalizedPath(pendingLowSpaceState.cardPath, activeCardPath) ||
      pendingLowSpaceState.sourceMode !== sourceMode
    ) {
      return null;
    }
    return pendingLowSpaceState;
  }, [activeCardPath, isCopying, isMounted, pendingLowSpaceState, sourceMode]);

  const tabCounts = useMemo(() => computeTabCounts(files), [files]);

  const missingLocalBytes = useMemo(
    () => files.reduce((sum, f) => (needsLocalCopy(f) ? sum + (f.file_size || 0) : sum), 0),
    [files]
  );

  const selectedMissingLocalBytes = useMemo(
    () => selectedMissingLocalFiles.reduce((sum, f) => sum + (f.file_size || 0), 0),
    [selectedMissingLocalFiles]
  );

  const handleOpenSettings = useCallback(() => {
    setIsSettingsOpen(true);
  }, []);

  const handleCloseSettings = useCallback(() => {
    setIsSettingsOpen(false);
  }, []);

  const handleOpenLogs = useCallback(() => {
    void fetchLogs();
    void fetchReceipts();
    setIsLogsOpen(true);
  }, [fetchLogs, fetchReceipts]);

  const handleCloseLogs = useCallback(() => {
    setIsLogsOpen(false);
  }, []);

  const handleTriggerScan = useCallback(() => {
    void handleScanCard();
  }, [handleScanCard]);

  const requestLocalCopy = useCallback(
    async (overrideFiles?: string[]) => {
      if (lowSpaceCheckInFlightRef.current || isExclusiveJobRunning || isCurrentSourceCopying) {
        return;
      }

      const startCardPath = activeCardPath;
      const startSourceMode = sourceMode;
      const isSelectionScoped = overrideFiles === undefined && selectedCount > 0;

      let candidates: CardFile[];
      if (overrideFiles !== undefined) {
        const overrideSet = new Set(overrideFiles);
        candidates = files.filter((f) => overrideSet.has(f.rel_path) && needsLocalCopy(f));
        if (candidates.length === 0) {
          await handleCopyNewToLocal({
            overrideFiles,
            selectedCount,
            selectedMissingLocalFiles,
            onClearSelection: clearSelection,
          });
          return;
        }
      } else if (selectedCount > 0) {
        candidates = selectedMissingLocalFiles;
        if (candidates.length === 0) {
          await handleCopyNewToLocal({
            selectedCount,
            selectedMissingLocalFiles,
            onClearSelection: clearSelection,
          });
          return;
        }
      } else {
        candidates = files.filter(needsLocalCopy);
        if (candidates.length === 0) {
          await handleCopyNewToLocal({
            selectedCount,
            selectedMissingLocalFiles,
            onClearSelection: clearSelection,
          });
          return;
        }
      }

      lowSpaceCheckInFlightRef.current = true;
      try {
        const latestStorage = await fetchLocalSaveStorage();
        const liveSource = activeSourceRef.current;
        if (
          !liveSource.isMounted ||
          !sameNormalizedPath(startCardPath, liveSource.cardPath) ||
          startSourceMode !== liveSource.sourceMode
        ) {
          pushToast(
            'warning',
            'Active Source Changed',
            'The active source changed while checking destination storage. Please retry.'
          );
          return;
        }

        const requiredBytes = candidates.reduce((sum, f) => sum + (f.file_size || 0), 0);

        if (latestStorage !== null && requiredBytes > latestStorage.free_bytes) {
          let remaining = latestStorage.free_bytes;
          let canFitCount = 0;
          let canFitBytes = 0;
          for (const f of candidates) {
            const sz = f.file_size || 0;
            if (sz <= remaining) {
              remaining -= sz;
              canFitCount += 1;
              canFitBytes += sz;
            }
          }
          setPendingLowSpaceState({
            modal: {
              destinationPath: latestStorage.path,
              freeBytes: latestStorage.free_bytes,
              totalBytes: latestStorage.total_bytes,
              requiredBytes,
              totalFiles: candidates.length,
              canFitCount,
              canFitBytes,
              overrideFiles,
            },
            cardPath: startCardPath,
            sourceMode: startSourceMode,
            candidateFiles: candidates,
            isSelectionScoped,
          });
          return;
        }

        await handleCopyNewToLocal({
          overrideFiles,
          selectedCount,
          selectedMissingLocalFiles,
          onClearSelection: clearSelection,
        });
      } finally {
        lowSpaceCheckInFlightRef.current = false;
      }
    },
    [
      activeCardPath,
      clearSelection,
      fetchLocalSaveStorage,
      files,
      handleCopyNewToLocal,
      isCurrentSourceCopying,
      isExclusiveJobRunning,
      pushToast,
      selectedCount,
      selectedMissingLocalFiles,
      sourceMode,
    ]
  );

  const handleCloseLowSpaceModal = useCallback(() => {
    setPendingLowSpaceState(null);
  }, []);

  const handleConfirmLowSpaceCopy = useCallback(() => {
    const pending = pendingLowSpaceState;
    if (!pending || isCopying || isExclusiveJobRunning) return;
    setPendingLowSpaceState(null);

    if (
      !isMounted ||
      !sameNormalizedPath(pending.cardPath, activeCardPath) ||
      pending.sourceMode !== sourceMode
    ) {
      pushToast(
        'warning',
        'Active Source Changed',
        'The active source changed since the low-space prompt opened. Please review and try again.'
      );
      return;
    }

    void handleCopyNewToLocal({
      overrideFiles: pending.modal.overrideFiles,
      selectedCount: pending.isSelectionScoped ? pending.candidateFiles.length : 0,
      selectedMissingLocalFiles: pending.isSelectionScoped ? pending.candidateFiles : [],
      onClearSelection: clearSelection,
    });
  }, [
    activeCardPath,
    clearSelection,
    handleCopyNewToLocal,
    isCopying,
    isExclusiveJobRunning,
    isMounted,
    pendingLowSpaceState,
    pushToast,
    sourceMode,
  ]);

  const handleBatchCopy = useCallback(() => {
    void requestLocalCopy();
  }, [requestLocalCopy]);

  const handleCopySingle = useCallback(
    (relPath: string) => {
      void requestLocalCopy([relPath]);
    },
    [requestLocalCopy]
  );

  const handleBatchUpload = useCallback(() => {
    void handleUploadToGDrive({
      selectedCount,
      selectedMissingCloudFiles,
      onClearSelection: clearSelection,
      onRequireSettings: handleOpenSettings,
    });
  }, [clearSelection, handleOpenSettings, handleUploadToGDrive, selectedCount, selectedMissingCloudFiles]);

  const handleUploadSingle = useCallback(
    (relPath: string) => {
      void handleUploadToGDrive({
        overrideFiles: [relPath],
        selectedCount,
        selectedMissingCloudFiles,
        onClearSelection: clearSelection,
        onRequireSettings: handleOpenSettings,
      });
    },
    [clearSelection, handleOpenSettings, handleUploadToGDrive, selectedCount, selectedMissingCloudFiles]
  );

  // F3 & F8: Snapshot exact target files (with id & rel_path) belonging to activeCardPath; never open if empty
  const openDeleteModalForFiles = useCallback(
    (targetFiles: CardFile[], isSelectionScoped: boolean) => {
      if (isCurrentSourceBusy || !isMounted || !activeCardPath) {
        return;
      }
      const validTargets = targetFiles.filter(
        (f) => !f.card_path || sameNormalizedPath(f.card_path, activeCardPath)
      );
      if (validTargets.length === 0) {
        return;
      }
      deleteSnapshotCounterRef.current += 1;
      setFrozenDeleteSnapshot({
        snapshotId: deleteSnapshotCounterRef.current,
        cardPath: activeCardPath,
        sourceMode,
        matchingStrictness,
        isSelectionScoped,
        files: validTargets.map((f) => ({
          id: f.id,
          card_path: f.card_path,
          rel_path: f.rel_path,
          filename: f.filename,
          file_size: f.file_size,
          overall_status: f.overall_status,
          local_status: f.local_status,
          local_path: f.local_path,
          gdrive_status: f.gdrive_status,
          gdrive_id: f.gdrive_id,
        })),
      });
    },
    [activeCardPath, isCurrentSourceBusy, isMounted, matchingStrictness, sourceMode]
  );

  const handleOpenDeleteModal = useCallback(() => {
    openDeleteModalForFiles(candidateFilesToDelete, selectedCount > 0);
  }, [candidateFilesToDelete, openDeleteModalForFiles, selectedCount]);

  const handleOpenDeleteCloudOnlyModal = useCallback(() => {
    const targets = selectedCount > 0 ? selectedCloudOnlyFiles : cloudOnlyFiles;
    openDeleteModalForFiles(targets, selectedCount > 0);
  }, [cloudOnlyFiles, openDeleteModalForFiles, selectedCloudOnlyFiles, selectedCount]);

  const handleOpenDeleteLocalOnlyModal = useCallback(() => {
    const targets = selectedCount > 0 ? selectedLocalOnlyFiles : localOnlyFiles;
    openDeleteModalForFiles(targets, selectedCount > 0);
  }, [localOnlyFiles, openDeleteModalForFiles, selectedCount, selectedLocalOnlyFiles]);

  const isCopyTargetOverlapping = useMemo(() => {
    if (sourceMode !== 'staging' || !activeCardPath) return false;
    const norm = (s: string) => s.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
    const isWithin = (child: string, parent: string) => {
      const c = norm(child);
      const p = norm(parent);
      return c === p || c.startsWith(`${p}/`);
    };
    const saveDir =
      settings.local_save_path ||
      settings.local_backup_paths_list?.[0] ||
      settings.local_backup_path ||
      '';
    if (!saveDir) return true;
    return isWithin(activeCardPath, saveDir) || isWithin(saveDir, activeCardPath);
  }, [
    activeCardPath,
    settings.local_backup_path,
    settings.local_backup_paths_list,
    settings.local_save_path,
    sourceMode,
  ]);

  const handleConfirmDelete = useCallback(
    async (snapshot: FrozenDeleteSnapshot, allowCloudOnly: boolean) => {
      await handleConfirmDeleteFromCard(snapshot, allowCloudOnly, clearSelection);
    },
    [clearSelection, handleConfirmDeleteFromCard]
  );

  const handleSelectAllFiltered = useCallback(
    (select: boolean) => {
      selectAll(filteredFiles, select);
    },
    [filteredFiles, selectAll]
  );

  const handleTriggerCloudIndex = useCallback(() => {
    void handleRefreshCloudIndex(handleOpenSettings);
  }, [handleOpenSettings, handleRefreshCloudIndex]);

  const handleTriggerLocalScan = useCallback(() => {
    void handleScanLocalBackup();
  }, [handleScanLocalBackup]);

  const handleTriggerMock = useCallback(() => {
    void handleGenerateMock();
  }, [handleGenerateMock]);

  const smartDeleteSourceMode = settings.smart_delete_source_mode || 'cloud_verified';
  const localCacheMode = String(settings.local_cache_mode || 'false').toLowerCase() === 'true';
  const localCacheMinFreeGb = Number.parseFloat(settings.local_cache_min_free_gb || '15') || 15;
  const cleanLowresPreviews = String(settings.clean_lowres_previews ?? 'true').toLowerCase() !== 'false';

  const removableDrives = useMemo(
    () => detectedDrives.filter((d) => d.is_removable && !d.is_backup_dest),
    [detectedDrives]
  );

  const allAvailableSourcePaths = useMemo(() => {
    const seen = new Set<string>();
    const out: string[] = [];
    const norm = (s: string) => s.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
    for (const d of removableDrives) {
      const k = norm(d.mountpoint);
      if (k && !seen.has(k)) {
        seen.add(k);
        out.push(d.mountpoint);
      }
    }
    for (const sp of stagingPaths) {
      const k = norm(sp);
      if (k && !seen.has(k)) {
        seen.add(k);
        out.push(sp);
      }
    }
    if (activeCardPath) {
      const k = norm(activeCardPath);
      if (k && !seen.has(k)) {
        seen.add(k);
        out.push(activeCardPath);
      }
    }
    return out;
  }, [activeCardPath, removableDrives, stagingPaths]);

  const handleTriggerSmartUpload = useCallback(() => {
    const selectedFilesList =
      selectedCount > 0 ? Array.from(selectedRelPaths) : null;
    void handleSmartUpload({
      cardPath: activeCardPath,
      files: selectedFilesList,
      deleteSourceMode: smartDeleteSourceMode,
      localCacheMode,
      localCacheMinFreeGb,
      cleanLowresPreviews,
      onClearSelection: clearSelection,
    });
  }, [
    activeCardPath,
    cleanLowresPreviews,
    clearSelection,
    handleSmartUpload,
    localCacheMinFreeGb,
    localCacheMode,
    selectedCount,
    selectedRelPaths,
    smartDeleteSourceMode,
  ]);

  const handleSmartUploadAllSources = useCallback(() => {
    if (allAvailableSourcePaths.length < 2) return;
    void handleSmartUpload({
      cardPaths: allAvailableSourcePaths,
      deleteSourceMode: smartDeleteSourceMode,
      localCacheMode,
      localCacheMinFreeGb,
      cleanLowresPreviews,
    });
  }, [
    allAvailableSourcePaths,
    cleanLowresPreviews,
    handleSmartUpload,
    localCacheMinFreeGb,
    localCacheMode,
    smartDeleteSourceMode,
  ]);

  return (
    <div className="min-h-screen bg-[#000000] text-[#ededed] flex flex-col font-sans selection:bg-[#27272a] selection:text-white">
      <Header
        onOpenSettings={handleOpenSettings}
        onOpenLogs={handleOpenLogs}
        logCount={logs.length}
      />

      <ToastContainer toasts={toasts} onDismiss={dismissToast} />

      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 py-5 space-y-5">
        {/* Source Switcher: External Storage vs Local Folders */}
        <div className="flex flex-wrap items-center justify-between gap-2.5 bg-[#0b0b0c] border border-[#27272a] rounded px-4 py-2.5">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-[#8e8e98] mr-1">
              External:
            </span>
            {(() => {
              const norm = (s: string) => s.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
              const renderSourceStatusBadges = (targetPath: string) => {
                const nt = norm(targetPath);
                const copyingThis = activeCopyPaths.some((p) => norm(p) === nt);
                const smartSyncingThis = activeSmartSyncPaths.some((p) => norm(p) === nt);
                const uploadingThis =
                  isUploadingDrive && Boolean(activeUploadSourcePath) && norm(activeUploadSourcePath) === nt;
                const qIdx = uploadQueue.findIndex((q) => norm(q.card_path) === nt);
                return (
                  <>
                    {smartSyncingThis && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#1c1c1f] text-[#4cc38a] border border-[#4cc38a]/40">
                        Smart Sync
                      </span>
                    )}
                    {copyingThis && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#1c1c1f] text-[#60a5fa] border border-[#60a5fa]/40">
                        Copying
                      </span>
                    )}
                    {uploadingThis && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#1c1c1f] text-[#a78bfa] border border-[#a78bfa]/40">
                        Uploading
                      </span>
                    )}
                    {!uploadingThis && qIdx >= 0 && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#1c1c1f] text-[#a78bfa] border border-[#27272a]">
                        Queued #{qIdx + 1}
                      </span>
                    )}
                  </>
                );
              };
              if (removableDrives.length > 0) {
                return removableDrives.map((d) => {
                  const isSelected =
                    sourceMode === 'card' && norm(activeCardPath) === norm(d.mountpoint);
                  const driveLabel = d.label && d.label !== d.mountpoint ? d.label : 'External Card';
                  return (
                    <div
                      key={d.mountpoint}
                      className={`flex items-center rounded border transition-colors ${
                        isSelected
                          ? 'bg-[#1c1c1f] border-[#ededed] text-[#ededed]'
                          : 'bg-[#121214] border-[#27272a] text-[#8e8e98] hover:text-[#ededed] hover:border-[#3f3f46]'
                      }`}
                    >
                      <button
                        type="button"
                        disabled={isExclusiveJobRunning}
                        onClick={() => void handleSelectCardDrive(d.mountpoint)}
                        className="flex items-center space-x-1.5 pl-3 pr-1.5 py-1.5 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                        title={`External removable drive: ${driveLabel} (${d.mountpoint})`}
                      >
                        <HardDrive className="w-3.5 h-3.5 shrink-0" />
                        <span>{driveLabel}</span>
                        <span className="text-[10px] font-mono opacity-80">({d.mountpoint})</span>
                        {d.has_dcim && (
                          <span className="w-1.5 h-1.5 rounded-full bg-[#4cc38a]" title="Media detected" />
                        )}
                        {renderSourceStatusBadges(d.mountpoint)}
                      </button>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          void handleEjectDrive(d.mountpoint);
                        }}
                        title={`Release / Eject ${driveLabel} (${d.mountpoint}) so Windows or the camera can format/unmount`}
                        aria-label={`Release / Eject ${driveLabel}`}
                        className="pr-2 pl-1 py-1.5 text-[#71717a] hover:text-[#d9a036] transition-colors cursor-pointer"
                      >
                        <Power className="w-3 h-3" />
                      </button>
                    </div>
                  );
                });
              }
              return (
                <button
                  type="button"
                  disabled={isExclusiveJobRunning}
                  onClick={() => void handleSwitchSourceMode('card')}
                  className={`flex items-center space-x-1.5 px-3 py-1.5 rounded text-xs font-medium border transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed ${
                    sourceMode === 'card'
                      ? 'bg-[#1c1c1f] border-[#ededed] text-[#ededed]'
                      : 'bg-[#121214] border-[#27272a] text-[#8e8e98] hover:text-[#ededed] hover:border-[#3f3f46]'
                  }`}
                  title={settings.cfx_path ? `External removable drive (${settings.cfx_path})` : 'External removable drive'}
                >
                  <HardDrive className="w-3.5 h-3.5 shrink-0" />
                  <span>External Card</span>
                  {settings.cfx_path && (
                    <span className="text-[10px] font-mono opacity-80">({settings.cfx_path})</span>
                  )}
                  {settings.cfx_path && renderSourceStatusBadges(settings.cfx_path)}
                </button>
              );
            })()}

            <span className="h-4 w-px bg-[#27272a] mx-1 hidden sm:inline-block" aria-hidden="true" />
            <span className="text-[11px] font-semibold uppercase tracking-wider text-[#8e8e98] mr-0.5">
              Local:
            </span>

            {stagingPaths.map((sp) => {
              const norm = (s: string) => s.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
              const isSelected = sourceMode === 'staging' && norm(activeCardPath) === norm(sp);
              const folderLabel = sp.split(/[/\\]/).filter(Boolean).pop() || sp;
              const copyingThis = activeCopyPaths.some((p) => norm(p) === norm(sp));
              const smartSyncingThis = activeSmartSyncPaths.some((p) => norm(p) === norm(sp));
              const isUploadingThis =
                isUploadingDrive && Boolean(activeUploadSourcePath) && norm(activeUploadSourcePath) === norm(sp);
              const queuePos = uploadQueue.findIndex((q) => norm(q.card_path) === norm(sp));
              return (
                <div
                  key={sp}
                  className={`group flex items-center rounded border transition-colors ${
                    isSelected
                      ? 'bg-[#1c1c1f] border-[#ededed] text-[#ededed]'
                      : 'bg-[#121214] border-[#27272a] text-[#8e8e98] hover:text-[#ededed] hover:border-[#3f3f46]'
                  }`}
                >
                  <button
                    type="button"
                    disabled={isExclusiveJobRunning}
                    onClick={() => void handleSwitchSourceMode('staging', sp)}
                    title={`Local folder: ${sp}`}
                    className="flex items-center space-x-1.5 pl-3 pr-1.5 py-1.5 text-xs font-medium cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
                  >
                    <FolderOpen className="w-3.5 h-3.5 shrink-0" />
                    <span className="max-w-[140px] truncate">{folderLabel}</span>
                    <span className="text-[10px] font-mono opacity-70 hidden sm:inline max-w-[150px] truncate">
                      ({sp})
                    </span>
                    {smartSyncingThis && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#121214] text-[#4cc38a] border border-[#4cc38a]/40">
                        Smart Sync
                      </span>
                    )}
                    {copyingThis && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#121214] text-[#60a5fa] border border-[#60a5fa]/40">
                        Copying
                      </span>
                    )}
                    {isUploadingThis && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#121214] text-[#a78bfa] border border-[#a78bfa]/40">
                        Uploading
                      </span>
                    )}
                    {!isUploadingThis && queuePos >= 0 && (
                      <span className="px-1.5 py-0.5 rounded text-[9px] font-semibold bg-[#121214] text-[#a78bfa] border border-[#27272a]">
                        Queued #{queuePos + 1}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    disabled={isExclusiveJobRunning}
                    onClick={(e) => {
                      e.stopPropagation();
                      void handleRemoveStagingSource(sp);
                    }}
                    aria-label={`Remove ${sp} from sources`}
                    title={`Remove ${sp}`}
                    className="pr-2 pl-0.5 py-1.5 text-[#71717a] hover:text-[#e5484d] transition-colors cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
                  >
                    <X className="w-3 h-3" />
                  </button>
                </div>
              );
            })}

            <button
              type="button"
              disabled={isExclusiveJobRunning}
              onClick={() => void handleAddStagingSource()}
              className="flex items-center space-x-1 px-2.5 py-1.5 rounded text-xs font-medium border border-dashed border-[#3f3f46] hover:border-[#ededed] text-[#8e8e98] hover:text-[#ededed] bg-[#121214] transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              title="Add another local folder to the source bar"
            >
              <Plus className="w-3.5 h-3.5" />
              <span>Add Local Folder</span>
            </button>
          </div>

          <div className="flex items-center gap-2">
            {allAvailableSourcePaths.length >= 2 && gdriveStatus?.authenticated && (
              <button
                type="button"
                disabled={isExclusiveJobRunning || isSmartSyncing}
                onClick={handleSmartUploadAllSources}
                title={`Download and Smart Upload all ${allAvailableSourcePaths.length} sources concurrently`}
                className="flex items-center space-x-1.5 px-3 py-1.5 rounded text-xs font-semibold bg-[#ededed] hover:bg-white text-[#0b0b0c] border border-[#ededed] transition-colors cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed"
              >
                <Zap className="w-3.5 h-3.5" />
                <span>Smart Upload All ({allAvailableSourcePaths.length})</span>
              </button>
            )}

            <span className="px-2.5 py-1 rounded text-[11px] font-mono bg-[#121214] border border-[#27272a] text-[#8e8e98]">
              {sourceMode === 'staging' ? 'Local Storage Folder' : 'External Removable Storage'}
            </span>
          </div>
        </div>

        {!isMounted || !activeCardPath ? (
          <StorageDonutHero
            cardPath={activeCardPath}
            isMounted={isMounted}
            driveInfo={driveInfo}
            stats={stats}
            sourceMode={sourceMode}
            selectedFilter={currentFilter}
            onSelectFilter={setCurrentFilter}
            onOpenSettings={handleOpenSettings}
            onGenerateMock={handleTriggerMock}
            isBusy={isCurrentSourceBusy}
          />
        ) : (
          <div className="bg-[#0b0b0c] border border-[#27272a] rounded p-4 sm:p-5">
            <div className="grid grid-cols-1 lg:grid-cols-12 gap-6 items-center">
              <div className="lg:col-span-5 flex flex-col items-center justify-center min-w-0">
                <StorageDonutHero
                  cardPath={activeCardPath}
                  isMounted={isMounted}
                  driveInfo={driveInfo}
                  stats={stats}
                  sourceMode={sourceMode}
                  selectedFilter={currentFilter}
                  onSelectFilter={setCurrentFilter}
                  onOpenSettings={handleOpenSettings}
                  onGenerateMock={handleTriggerMock}
                  embedded={true}
                  onScanCard={handleTriggerScan}
                  isScanning={isScanning}
                  isBusy={isCurrentSourceBusy}
                />
              </div>

              <div className="lg:col-span-7 flex flex-col justify-center space-y-4 min-w-0">
                <ActionBar
                  onCopyNewToLocal={handleBatchCopy}
                  onSmartUpload={handleTriggerSmartUpload}
                  onUploadToGDrive={handleBatchUpload}
                  onDeleteFromCard={handleOpenDeleteModal}
                  onDeleteCloudOnly={handleOpenDeleteCloudOnlyModal}
                  onDeleteLocalOnly={handleOpenDeleteLocalOnlyModal}
                  onRefreshCloudIndex={handleTriggerCloudIndex}
                  onScanLocalBackup={handleTriggerLocalScan}
                  onCleanPreviews={() => void handleCleanPreviews()}
                  onChangeSmartDeleteMode={(mode) =>
                    void handleSaveSettings({ smart_delete_source_mode: mode })
                  }
                  onToggleLocalCacheMode={() =>
                    void handleSaveSettings({
                      local_cache_mode: localCacheMode ? 'false' : 'true',
                    })
                  }
                  isBusy={isCurrentSourceBusy}
                  isExclusiveBusy={isExclusiveJobRunning}
                  isStagingMode={sourceMode === 'staging'}
                  isCopyTargetOverlapping={isCopyTargetOverlapping}
                  localSaveStorage={localSaveStorage}
                  missingLocalBytes={missingLocalBytes}
                  selectedMissingLocalBytes={selectedMissingLocalBytes}
                  isCopying={isCurrentSourceCopying}
                  isSmartSyncing={isCurrentSourceSmartSyncing}
                  isUploadingDrive={isCurrentSourceUploading}
                  isDeleting={isDeleting}
                  isIndexingCloud={isIndexingCloud}
                  isIndexingLocal={isIndexingLocal}
                  isCleaningPreviews={isCleaningPreviews}
                  isDriveAuthenticated={Boolean(gdriveStatus?.authenticated)}
                  missingLocalCount={tabCounts.missingLocal}
                  missingCloudCount={tabCounts.missingCloud}
                  safeToDeleteCount={defaultDeleteFiles.length}
                  cloudOnlyDeleteCount={cloudOnlyFiles.length}
                  localOnlyDeleteCount={localOnlyFiles.length}
                  selectedCount={selectedCount}
                  selectedMissingLocalCount={selectedMissingLocalFiles.length}
                  selectedMissingCloudCount={selectedMissingCloudFiles.length}
                  selectedSafeToDeleteCount={backedUpSelectedFiles.length}
                  selectedCloudOnlyDeleteCount={selectedCloudOnlyFiles.length}
                  selectedLocalOnlyDeleteCount={selectedLocalOnlyFiles.length}
                  localCacheCount={localCacheCount}
                  gdriveCacheCount={gdriveCacheCount}
                  smartDeleteSourceMode={smartDeleteSourceMode}
                  localCacheMode={localCacheMode}
                  previewStats={previewStats}
                  hasAnySource={allAvailableSourcePaths.length > 0}
                  embedded={true}
                />

                <FilterTabs
                  currentFilter={currentFilter}
                  onFilterChange={setCurrentFilter}
                  searchQuery={searchQuery}
                  onSearchChange={setSearchQuery}
                  selectedExt={selectedExt}
                  onExtChange={setSelectedExt}
                  counts={tabCounts}
                  totalFiles={files.length}
                  filteredCount={filteredFiles.length}
                  selectedCount={selectedCount}
                  onClearSelection={clearSelection}
                  viewMode={viewMode}
                  onViewModeChange={setViewMode}
                />
              </div>
            </div>
          </div>
        )}

        {viewMode === 'grid' ? (
          <FileGrid
            files={filteredFiles}
            selectedRelPaths={selectedRelPaths}
            selectedMissingLocalCount={selectedMissingLocalFiles.length}
            selectedMissingCloudCount={selectedMissingCloudFiles.length}
            selectedSafeToDeleteCount={backedUpSelectedFiles.length}
            isBusy={isCurrentSourceBusy}
            isExclusiveBusy={isExclusiveJobRunning}
            isStagingMode={sourceMode === 'staging'}
            isCopyTargetOverlapping={isCopyTargetOverlapping}
            isCopying={isCurrentSourceCopying}
            isUploadingDrive={isCurrentSourceUploading}
            isDriveAuthenticated={Boolean(gdriveStatus?.authenticated)}
            onToggleSelect={toggleSelect}
            onOpenLocal={handleOpenLocal}
            onUploadSelectedToDrive={handleBatchUpload}
            onCopySelectedToLocal={handleBatchCopy}
            onDeleteSelectedFromCard={handleOpenDeleteModal}
            onUploadSingle={handleUploadSingle}
          />
        ) : (
          <FileTable
            files={filteredFiles}
            selectedRelPaths={selectedRelPaths}
            isBusy={isCurrentSourceBusy}
            isExclusiveBusy={isExclusiveJobRunning}
            isStagingMode={sourceMode === 'staging'}
            isCopyTargetOverlapping={isCopyTargetOverlapping}
            isCopying={isCurrentSourceCopying}
            isUploadingDrive={isCurrentSourceUploading}
            isDriveAuthenticated={Boolean(gdriveStatus?.authenticated)}
            onToggleSelect={toggleSelect}
            onSelectAll={handleSelectAllFiltered}
            onCopySingle={handleCopySingle}
            onUploadSingle={handleUploadSingle}
          />
        )}
      </main>

      {activeDeleteSnapshot !== null && activeDeleteSnapshot.files.length > 0 && (
        <DeleteConfirmModal
          key={activeDeleteSnapshot.snapshotId}
          snapshot={activeDeleteSnapshot}
          onClose={closeDeleteModal}
          onConfirmDelete={handleConfirmDelete}
          isDeleting={isDeleting}
          progressStore={progressStore}
        />
      )}

      {activeLowSpaceState !== null && (
        <LowSpaceConfirmModal
          pending={activeLowSpaceState.modal}
          onClose={handleCloseLowSpaceModal}
          onConfirmCopyUntilFull={handleConfirmLowSpaceCopy}
          isCopying={isCurrentSourceCopying}
        />
      )}

      <ProgressBar
        store={progressStore}
        uploadQueue={uploadQueue}
        onRemoveQueuedUpload={handleRemoveQueuedUpload}
        onClearUploadQueue={handleClearUploadQueue}
      />

      <SettingsModal
        isOpen={isSettingsOpen}
        onClose={handleCloseSettings}
        settings={settings}
        onSaveSettings={handleSaveSettings}
        detectedDrives={detectedDrives}
        gdriveStatus={gdriveStatus}
        localFolderCounts={localFolderCounts}
        gdriveFolderCounts={gdriveFolderCounts}
        onConnectGDrive={handleConnectGDrive}
        onDisconnectGDrive={handleDisconnectGDrive}
        onImportCredentials={handleImportCredentials}
        onRefreshCloudIndex={handleTriggerCloudIndex}
        onScanLocalDir={handleTriggerLocalScan}
        onGenerateMock={handleGenerateMock}
        onEvictLocalCache={handleEvictLocalCache}
        isEvictingCache={isEvictingCache}
        isMockLoading={isMockLoading}
        isBusy={isJobRunning}
      />

      <LogDrawer
        isOpen={isLogsOpen}
        onClose={handleCloseLogs}
        logs={logs}
        onRefresh={fetchLogs}
        receipts={receipts}
        onRefreshReceipts={fetchReceipts}
        onDownloadReceipt={handleDownloadReceipt}
        onOpenReceiptsFolder={handleOpenReceiptsFolder}
      />
    </div>
  );
}

export default App;
