import React, { useState, useEffect, useRef, useCallback } from 'react';
import {
  X,
  HardDrive,
  Folder,
  Cloud,
  RefreshCw,
  Save,
  HelpCircle,
  FileCode,
  Plus,
  Trash2,
  CheckCircle,
  Sliders,
  FolderOpen,
  Loader2,
  Sparkles,
  FolderPlus,
  AlertCircle,
  Zap,
  Database,
  Upload,
  Smartphone,
  Copy,
  Check,
  Send,
  Eye,
  EyeOff,
  ShieldCheck,
} from 'lucide-react';
import { apiGet, apiPost, ApiError } from '../api/client';
import type {
  AppSettings,
  BrowseFolderResponse,
  DriveInfo,
  GDriveStatus,
  MatchingStrictness,
  RemoteMonitorInfo,
  SmartDeleteSourceMode,
} from '../types';

interface SettingsModalProps {
  isOpen: boolean;
  onClose: () => void;
  settings: AppSettings;
  onSaveSettings: (newSettings: Partial<AppSettings>) => Promise<void>;
  detectedDrives: DriveInfo[];
  gdriveStatus: GDriveStatus | null;
  localFolderCounts?: Record<string, number>;
  gdriveFolderCounts?: Record<string, number>;
  onConnectGDrive: () => Promise<void>;
  onDisconnectGDrive: () => Promise<void>;
  onImportCredentials?: () => Promise<void>;
  onRefreshCloudIndex: () => void;
  onScanLocalDir: () => void;
  onGenerateMock?: () => Promise<void>;
  onEvictLocalCache?: (targetGb?: number) => Promise<unknown>;
  isEvictingCache?: boolean;
  isMockLoading?: boolean;
  isBusy?: boolean;
}

function cleanPathInput(input: string): string {
  if (!input) return '';
  return input.replace(/"/g, '').trim();
}

function stripDoubleQuotes(input: string): string {
  return input ? input.replace(/"/g, '') : '';
}

function normalizePath(input: string): string {
  return cleanPathInput(input).replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

function pathsOverlap(a: string, b: string): boolean {
  const na = normalizePath(a);
  const nb = normalizePath(b);
  if (!na || !nb) return false;
  return na === nb || nb.startsWith(`${na}/`) || na.startsWith(`${nb}/`);
}

function isBareDriveRoot(input: string): boolean {
  const cleaned = cleanPathInput(input);
  return /^[a-zA-Z]:[\\/]?$/.test(cleaned) || cleaned === '/';
}

function isProtectedSystemPath(input: string): boolean {
  const n = normalizePath(input);
  if (!n) return false;
  if (n === 'c:' || n === '/' || n === 'c:/users') return true;
  const protectedPrefixes = [
    'c:/windows',
    'c:/program files',
    'c:/program files (x86)',
    'c:/programdata',
  ];
  return protectedPrefixes.some((prefix) => n === prefix || n.startsWith(`${prefix}/`));
}

function getNormalizedFolderCount(counts: Record<string, number>, targetPath: string): number | undefined {
  if (counts[targetPath] !== undefined) return counts[targetPath];
  const targetNorm = normalizePath(targetPath);
  for (const [k, v] of Object.entries(counts)) {
    if (normalizePath(k) === targetNorm) return v;
  }
  return undefined;
}

function parseFolderId(input: string): string {
  const val = cleanPathInput(input);
  const folderMatch = val.match(/folders\/([a-zA-Z0-9_-]+)/);
  if (folderMatch) return folderMatch[1];
  const idMatch = val.match(/[?&]id=([a-zA-Z0-9_-]+)/);
  if (idMatch) return idMatch[1];
  return val;
}

export const SettingsModal: React.FC<SettingsModalProps> = ({
  isOpen,
  onClose,
  settings,
  onSaveSettings,
  detectedDrives,
  gdriveStatus,
  localFolderCounts = {},
  gdriveFolderCounts = {},
  onConnectGDrive,
  onDisconnectGDrive,
  onImportCredentials,
  onRefreshCloudIndex,
  onScanLocalDir,
  onGenerateMock,
  onEvictLocalCache,
  isEvictingCache = false,
  isMockLoading = false,
  isBusy = false,
}) => {
  const [cfxPath, setCfxPath] = useState('');
  const [stagingPath, setStagingPath] = useState('');
  const [stagingPaths, setStagingPaths] = useState<string[]>([]);
  const [newStagingPath, setNewStagingPath] = useState('');
  const [localPaths, setLocalPaths] = useState<string[]>([]);
  const [localSavePath, setLocalSavePath] = useState('');
  const [newLocalPath, setNewLocalPath] = useState('');

  const [gdriveFolders, setGdriveFolders] = useState<string[]>([]);
  const [gdriveSaveFolder, setGdriveSaveFolder] = useState('');
  const [newGdriveFolder, setNewGdriveFolder] = useState('');
  const [searchEntireDrive, setSearchEntireDrive] = useState(false);

  const [matchingStrictness, setMatchingStrictness] = useState<MatchingStrictness>('filename_only');
  const [stage2IntegrityEnabled, setStage2IntegrityEnabled] = useState(false);
  const [autoScan, setAutoScan] = useState(true);
  const [smartDeleteMode, setSmartDeleteMode] = useState<SmartDeleteSourceMode>('cloud_verified');
  const [localCacheMode, setLocalCacheMode] = useState(false);
  const [localCacheMinFreeGb, setLocalCacheMinFreeGb] = useState('15');
  const [cleanLowresPreviews, setCleanLowresPreviews] = useState(true);
  const [perCameraRouting, setPerCameraRouting] = useState(false);

  const [remoteMonitorEnabled, setRemoteMonitorEnabled] = useState(false);
  const [remoteMonitorPort, setRemoteMonitorPort] = useState('8765');
  const [remoteInfo, setRemoteInfo] = useState<RemoteMonitorInfo | null>(null);
  const [discordNotifyEnabled, setDiscordNotifyEnabled] = useState(false);
  const [discordWebhookUrl, setDiscordWebhookUrl] = useState('');
  const [discordMentionUserId, setDiscordMentionUserId] = useState('');
  const [showWebhookUrl, setShowWebhookUrl] = useState(false);
  const [copiedField, setCopiedField] = useState<string | null>(null);
  const [isRegeneratingToken, setIsRegeneratingToken] = useState(false);
  const [isTestingDiscord, setIsTestingDiscord] = useState(false);
  const [discordTestFeedback, setDiscordTestFeedback] = useState<{ ok: boolean; message: string } | null>(null);

  const [isSaving, setIsSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [isAuthLoading, setIsAuthLoading] = useState(false);
  const [showDriveHelp, setShowDriveHelp] = useState(false);
  const [isBrowsingCfx, setIsBrowsingCfx] = useState(false);
  const [isBrowsingStaging, setIsBrowsingStaging] = useState(false);
  const [isBrowsingLocal, setIsBrowsingLocal] = useState(false);

  const wasOpenRef = useRef<boolean>(false);
  const isMountedRef = useRef<boolean>(true);
  const browseAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    isMountedRef.current = true;
    return () => {
      isMountedRef.current = false;
      browseAbortRef.current?.abort();
      browseAbortRef.current = null;
    };
  }, []);

  const hydrateFromSettings = useCallback((src: AppSettings) => {
    setCfxPath(src.cfx_path || '');
    const stPaths =
      src.staging_paths_list ||
      (typeof src.staging_path === 'string' && src.staging_path ? [src.staging_path] : []);
    setStagingPaths(stPaths);
    setStagingPath(src.staging_path || (stPaths.length > 0 ? stPaths[0] : ''));

    const lPaths =
      src.local_backup_paths_list ||
      (typeof src.local_backup_path === 'string' && src.local_backup_path
        ? [src.local_backup_path]
        : []);
    setLocalPaths(lPaths);
    setLocalSavePath(src.local_save_path || (lPaths.length > 0 ? lPaths[0] : ''));

    const gFolders =
      src.gdrive_folder_ids_list ||
      (typeof src.gdrive_folder_id === 'string' && src.gdrive_folder_id
        ? [src.gdrive_folder_id]
        : []);
    setGdriveFolders(gFolders);
    setGdriveSaveFolder(src.gdrive_save_folder_id || (gFolders.length > 0 ? gFolders[0] : ''));

    setSearchEntireDrive(src.gdrive_search_entire_drive === 'true');
    setMatchingStrictness(src.matching_strictness || 'filename_only');
    setStage2IntegrityEnabled(src.stage2_integrity_enabled === 'true');
    setAutoScan(src.auto_scan_on_mount !== 'false');
    setSmartDeleteMode(src.smart_delete_source_mode || 'cloud_verified');
    setLocalCacheMode(src.local_cache_mode === 'true');
    setLocalCacheMinFreeGb(src.local_cache_min_free_gb || '15');
    setCleanLowresPreviews(src.clean_lowres_previews !== 'false');
    setPerCameraRouting(src.per_camera_routing === 'true');
    setRemoteMonitorEnabled(src.remote_monitor_enabled === 'true');
    setRemoteMonitorPort(src.remote_monitor_port || '8765');
    setDiscordNotifyEnabled(src.discord_notify_enabled === 'true');
    setDiscordWebhookUrl(src.discord_webhook_url || '');
    setDiscordMentionUserId(src.discord_mention_user_id || '');
    setDiscordTestFeedback(null);
    setCopiedField(null);
    setSaveError(null);
  }, []);

  const fetchRemoteInfo = useCallback(async () => {
    try {
      const info = await apiGet<RemoteMonitorInfo>('/api/remote/info');
      if (isMountedRef.current) {
        setRemoteInfo(info);
      }
    } catch {
      // Ignore transient errors when modal closes
    }
  }, []);

  // Hydrate form state cleanly when modal opens so in-flight responses cannot clobber user edits
  useEffect(() => {
    if (isOpen && !wasOpenRef.current) {
      hydrateFromSettings(settings);
      void fetchRemoteInfo();
    }
    wasOpenRef.current = isOpen;
  }, [fetchRemoteInfo, hydrateFromSettings, isOpen, settings]);

  const isModalBusy = isSaving || isBrowsingCfx || isBrowsingStaging || isBrowsingLocal || isAuthLoading;

  // Escape-to-close
  useEffect(() => {
    if (!isOpen) return;
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !isModalBusy) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [isOpen, isModalBusy, onClose]);

  const persistPartial = useCallback(
    async (patch: Partial<AppSettings>): Promise<boolean> => {
      setSaveError(null);
      try {
        await onSaveSettings(patch);
        return true;
      } catch (err) {
        const message =
          err instanceof ApiError || err instanceof Error
            ? err.message
            : 'Failed to save configuration.';
        if (isMountedRef.current) {
          setSaveError(message);
        }
        return false;
      }
    },
    [onSaveSettings]
  );

  if (!isOpen) return null;

  const validateCardPath = (candidate: string, backups: string[]): string | null => {
    if (!candidate) return null;
    if (isProtectedSystemPath(candidate)) {
      return `Refusing to use protected system directory "${candidate}" as a CFexpress card.`;
    }
    const overlapping = backups.find((lp) => pathsOverlap(candidate, lp));
    if (overlapping) {
      return `Refusing "${candidate}" as CFexpress card because it overlaps Local Backup "${overlapping}".`;
    }
    return null;
  };

  const validateStagingCandidate = (candidate: string): string | null => {
    if (!candidate) return null;
    if (isProtectedSystemPath(candidate)) {
      return `Refusing to use protected system directory "${candidate}" as a Quick Dump folder.`;
    }
    if (isBareDriveRoot(candidate)) {
      return `Refusing bare drive root "${candidate}" as a Quick Dump folder. Choose a dedicated subfolder (e.g. D:\\QuickDump).`;
    }
    return null;
  };

  const validateLocalBackupCandidate = (candidate: string, currentCfx: string): string | null => {
    if (!candidate) return null;
    if (isProtectedSystemPath(candidate)) {
      return `Refusing to use protected system directory "${candidate}" as a Local Backup destination.`;
    }
    if (currentCfx && pathsOverlap(candidate, currentCfx)) {
      return `Refusing "${candidate}" as Local Backup because it overlaps CFexpress Card "${currentCfx}".`;
    }
    return null;
  };

  const browseFolder = async (initialDir = ''): Promise<string | null> => {
    browseAbortRef.current?.abort();
    const controller = new AbortController();
    browseAbortRef.current = controller;
    const timeoutId = setTimeout(() => controller.abort(), 95000);
    try {
      const data = await apiPost<BrowseFolderResponse>(
        '/api/browse-folder',
        { initial_dir: cleanPathInput(initialDir) },
        controller.signal
      );
      if (!isMountedRef.current || controller.signal.aborted) return null;
      return data.path ? cleanPathInput(data.path) : null;
    } catch (err) {
      if (isMountedRef.current && err instanceof Error && err.name !== 'AbortError') {
        setSaveError(err.message);
      }
      return null;
    } finally {
      clearTimeout(timeoutId);
      if (browseAbortRef.current === controller) {
        browseAbortRef.current = null;
      }
    }
  };

  const commitCfxPath = async (rawPath: string) => {
    const cleanP = cleanPathInput(rawPath);
    const err = validateCardPath(cleanP, localPaths);
    if (err) {
      setSaveError(err);
      setCfxPath(settings.cfx_path || '');
      return;
    }
    const prev = cfxPath;
    setCfxPath(cleanP);
    const ok = await persistPartial({ cfx_path: cleanP, active_source_mode: 'card' });
    if (!ok && isMountedRef.current) {
      setCfxPath(prev);
    }
  };

  const handleBrowseCfx = async () => {
    setIsBrowsingCfx(true);
    try {
      const path = await browseFolder(cfxPath);
      if (path && isMountedRef.current) {
        await commitCfxPath(path);
      }
    } finally {
      if (isMountedRef.current) setIsBrowsingCfx(false);
    }
  };

  const addStagingPath = async (rawPath: string, clearInput: boolean) => {
    const cleanP = cleanPathInput(rawPath);
    if (!cleanP) return;
    const err = validateStagingCandidate(cleanP);
    if (err) {
      setSaveError(err);
      return;
    }
    const prevPaths = stagingPaths;
    const prevActive = stagingPath;
    const existing = prevPaths.find((p) => normalizePath(p) === normalizePath(cleanP));
    const updated = existing ? prevPaths : [...prevPaths, cleanP];
    const nextActive = existing || cleanP;
    setStagingPaths(updated);
    setStagingPath(nextActive);
    if (clearInput) setNewStagingPath('');
    const ok = await persistPartial({ staging_paths: updated, staging_path: nextActive });
    if (!ok && isMountedRef.current) {
      setStagingPaths(prevPaths);
      setStagingPath(prevActive);
      if (clearInput) setNewStagingPath(cleanP);
    }
  };

  const handleBrowseStaging = async () => {
    setIsBrowsingStaging(true);
    try {
      const path = await browseFolder(newStagingPath || stagingPath || 'D:\\');
      if (path && isMountedRef.current) {
        await addStagingPath(path, true);
      }
    } finally {
      if (isMountedRef.current) setIsBrowsingStaging(false);
    }
  };

  const handleAddStagingManual = async () => {
    await addStagingPath(newStagingPath, true);
  };

  const handleRemoveStaging = async (pathToRemove: string) => {
    const prevPaths = stagingPaths;
    const prevActive = stagingPath;
    const updated = prevPaths.filter((p) => normalizePath(p) !== normalizePath(pathToRemove));
    const nextActive =
      normalizePath(prevActive) === normalizePath(pathToRemove) ? updated[0] || '' : prevActive;
    setStagingPaths(updated);
    setStagingPath(nextActive);
    const ok = await persistPartial({
      staging_paths: updated,
      staging_path: nextActive,
      ...(updated.length === 0 ? { active_source_mode: 'card' } : {}),
    });
    if (!ok && isMountedRef.current) {
      setStagingPaths(prevPaths);
      setStagingPath(prevActive);
    }
  };

  const addLocalBackupPath = async (rawPath: string) => {
    const cleanP = cleanPathInput(rawPath);
    if (!cleanP) return;
    const err = validateLocalBackupCandidate(cleanP, cfxPath);
    if (err) {
      setSaveError(err);
      return;
    }
    if (localPaths.some((p) => normalizePath(p) === normalizePath(cleanP))) {
      setNewLocalPath('');
      return;
    }
    const prevPaths = localPaths;
    const prevSave = localSavePath;
    const updated = [...prevPaths, cleanP];
    const saveDest = prevSave || updated[0];
    setLocalPaths(updated);
    setLocalSavePath(saveDest);
    setNewLocalPath('');
    const ok = await persistPartial({
      local_backup_paths: updated,
      local_backup_path: saveDest,
      local_save_path: saveDest,
    });
    if (!ok && isMountedRef.current) {
      setLocalPaths(prevPaths);
      setLocalSavePath(prevSave);
      setNewLocalPath(cleanP);
    }
  };

  const handleBrowseLocal = async () => {
    setIsBrowsingLocal(true);
    try {
      const path = await browseFolder(newLocalPath || (localPaths.length > 0 ? localPaths[0] : ''));
      if (path && isMountedRef.current) {
        await addLocalBackupPath(path);
      }
    } finally {
      if (isMountedRef.current) setIsBrowsingLocal(false);
    }
  };

  const handleSelectCfx = async (path: string) => {
    await commitCfxPath(path);
  };

  const handleSetLocalSavePath = async (path: string) => {
    const cleanP = cleanPathInput(path);
    const prevSave = localSavePath;
    setLocalSavePath(cleanP);
    const ok = await persistPartial({
      local_save_path: cleanP,
      local_backup_path: cleanP,
      local_backup_paths: localPaths,
    });
    if (!ok && isMountedRef.current) {
      setLocalSavePath(prevSave);
    }
  };

  const handleSetGdriveSaveFolder = async (folderId: string) => {
    const cleanId = parseFolderId(cleanPathInput(folderId));
    const prevSave = gdriveSaveFolder;
    setGdriveSaveFolder(cleanId);
    const ok = await persistPartial({
      gdrive_save_folder_id: cleanId,
      gdrive_folder_id: cleanId,
      gdrive_folder_ids: gdriveFolders,
    });
    if (!ok && isMountedRef.current) {
      setGdriveSaveFolder(prevSave);
    }
  };

  const handleSelectMatchingStrictness = async (mode: MatchingStrictness) => {
    const prev = matchingStrictness;
    setMatchingStrictness(mode);
    const ok = await persistPartial({ matching_strictness: mode });
    if (!ok && isMountedRef.current) {
      setMatchingStrictness(prev);
    }
  };

  const handleAddLocalPath = async () => {
    await addLocalBackupPath(newLocalPath);
  };

  const handleRemoveLocalPath = async (index: number) => {
    const prevPaths = localPaths;
    const prevSave = localSavePath;
    const removedPath = prevPaths[index];
    const updated = prevPaths.filter((_, i) => i !== index);
    const newSave =
      normalizePath(prevSave) === normalizePath(removedPath) ? updated[0] || '' : prevSave;
    setLocalPaths(updated);
    setLocalSavePath(newSave);
    const ok = await persistPartial({
      local_backup_paths: updated,
      local_backup_path: newSave,
      local_save_path: newSave,
    });
    if (!ok && isMountedRef.current) {
      setLocalPaths(prevPaths);
      setLocalSavePath(prevSave);
    }
  };

  const handleAddGdriveFolder = async () => {
    const raw = newGdriveFolder.trim();
    if (!raw) return;
    const cleanId = parseFolderId(raw);
    if (!cleanId || gdriveFolders.includes(cleanId)) {
      setNewGdriveFolder('');
      return;
    }
    const prevFolders = gdriveFolders;
    const prevSave = gdriveSaveFolder;
    const updated = [...prevFolders, cleanId];
    const saveDest = prevSave || updated[0];
    setGdriveFolders(updated);
    setNewGdriveFolder('');
    setGdriveSaveFolder(saveDest);
    const ok = await persistPartial({
      gdrive_folder_ids: updated,
      gdrive_folder_id: saveDest,
      gdrive_save_folder_id: saveDest,
    });
    if (!ok && isMountedRef.current) {
      setGdriveFolders(prevFolders);
      setGdriveSaveFolder(prevSave);
      setNewGdriveFolder(raw);
    }
  };

  const handleRemoveGdriveFolder = async (index: number) => {
    const prevFolders = gdriveFolders;
    const prevSave = gdriveSaveFolder;
    const removedFolder = prevFolders[index];
    const updated = prevFolders.filter((_, i) => i !== index);
    const newSave = prevSave === removedFolder ? updated[0] || '' : prevSave;
    setGdriveFolders(updated);
    setGdriveSaveFolder(newSave);
    const ok = await persistPartial({
      gdrive_folder_ids: updated,
      gdrive_folder_id: newSave,
      gdrive_save_folder_id: newSave,
    });
    if (!ok && isMountedRef.current) {
      setGdriveFolders(prevFolders);
      setGdriveSaveFolder(prevSave);
    }
  };

  const handleToggleSearchEntireDrive = async (val: boolean) => {
    const prev = searchEntireDrive;
    setSearchEntireDrive(val);
    const ok = await persistPartial({ gdrive_search_entire_drive: val ? 'true' : 'false' });
    if (!ok && isMountedRef.current) {
      setSearchEntireDrive(prev);
    }
  };

  const handleToggleStage2Integrity = async (val: boolean) => {
    const prev = stage2IntegrityEnabled;
    setStage2IntegrityEnabled(val);
    const ok = await persistPartial({ stage2_integrity_enabled: val ? 'true' : 'false' });
    if (!ok && isMountedRef.current) {
      setStage2IntegrityEnabled(prev);
    }
  };

  const handleToggleAutoScan = async (val: boolean) => {
    const prev = autoScan;
    setAutoScan(val);
    const ok = await persistPartial({ auto_scan_on_mount: val ? 'true' : 'false' });
    if (!ok && isMountedRef.current) {
      setAutoScan(prev);
    }
  };

  const handleSave = async () => {
    setSaveError(null);
    const finalLocalPaths = [...localPaths];
    const trimmedLocal = cleanPathInput(newLocalPath);
    if (trimmedLocal && !finalLocalPaths.some((p) => normalizePath(p) === normalizePath(trimmedLocal))) {
      finalLocalPaths.push(trimmedLocal);
    }

    const finalStagingPaths = [...stagingPaths];
    let nextStagingActive = stagingPath;
    const trimmedStaging = cleanPathInput(newStagingPath);
    if (trimmedStaging) {
      const stagingErr = validateStagingCandidate(trimmedStaging);
      if (stagingErr) {
        setSaveError(stagingErr);
        return;
      }
      const existingStaging = finalStagingPaths.find(
        (p) => normalizePath(p) === normalizePath(trimmedStaging)
      );
      if (!existingStaging) {
        finalStagingPaths.push(trimmedStaging);
      }
      nextStagingActive = existingStaging || trimmedStaging;
    }

    const cleanedCfx = cleanPathInput(cfxPath);
    for (const lp of finalLocalPaths) {
      const localErr = validateLocalBackupCandidate(lp, cleanedCfx);
      if (localErr) {
        setSaveError(localErr);
        return;
      }
    }
    const cfxErr = validateCardPath(cleanedCfx, finalLocalPaths);
    if (cfxErr) {
      setSaveError(cfxErr);
      return;
    }

    const saveDest = localSavePath || finalLocalPaths[0] || '';

    const finalGdriveFolders = [...gdriveFolders];
    const rawGdrive = newGdriveFolder.trim();
    if (rawGdrive) {
      const cleanGdrive = parseFolderId(rawGdrive);
      if (cleanGdrive && !finalGdriveFolders.includes(cleanGdrive)) {
        finalGdriveFolders.push(cleanGdrive);
      }
    }
    const gdriveDest = gdriveSaveFolder || finalGdriveFolders[0] || '';

    setIsSaving(true);
    try {
      const initialCfx = cleanPathInput(settings.cfx_path || '');
      const parsedMinGb = Math.max(1, Number.parseFloat(localCacheMinFreeGb) || 15);
      await onSaveSettings({
        ...(cleanedCfx !== initialCfx ? { cfx_path: cleanedCfx } : {}),
        staging_paths: finalStagingPaths,
        staging_path: nextStagingActive || finalStagingPaths[0] || '',
        local_backup_paths: finalLocalPaths,
        local_backup_path: saveDest,
        local_save_path: saveDest,
        gdrive_folder_ids: finalGdriveFolders,
        gdrive_folder_id: gdriveDest,
        gdrive_save_folder_id: gdriveDest,
        gdrive_search_entire_drive: searchEntireDrive ? 'true' : 'false',
        matching_strictness: matchingStrictness,
        stage2_integrity_enabled: stage2IntegrityEnabled ? 'true' : 'false',
        auto_scan_on_mount: autoScan ? 'true' : 'false',
        smart_delete_source_mode: smartDeleteMode,
        local_cache_mode: localCacheMode ? 'true' : 'false',
        local_cache_min_free_gb: String(parsedMinGb),
        clean_lowres_previews: cleanLowresPreviews ? 'true' : 'false',
        per_camera_routing: perCameraRouting ? 'true' : 'false',
        remote_monitor_enabled: remoteMonitorEnabled ? 'true' : 'false',
        remote_monitor_port: String(Math.max(1024, Math.min(65535, Number.parseInt(remoteMonitorPort, 10) || 8765))),
        discord_notify_enabled: discordNotifyEnabled ? 'true' : 'false',
        discord_webhook_url: discordWebhookUrl.trim(),
        discord_mention_user_id: discordMentionUserId.trim(),
      });
      onClose();
    } catch (err) {
      const message =
        err instanceof ApiError || err instanceof Error
          ? err.message
          : 'Failed to save configuration.';
      if (isMountedRef.current) setSaveError(message);
    } finally {
      if (isMountedRef.current) setIsSaving(false);
    }
  };

  const handleConnect = async () => {
    setIsAuthLoading(true);
    try {
      await onConnectGDrive();
    } finally {
      if (isMountedRef.current) setIsAuthLoading(false);
    }
  };

  const handleDisconnect = async () => {
    setIsAuthLoading(true);
    try {
      await onDisconnectGDrive();
    } finally {
      if (isMountedRef.current) setIsAuthLoading(false);
    }
  };

  const handleMockClick = async () => {
    if (!onGenerateMock) return;
    await onGenerateMock();
    onClose();
  };

  const handleCopyText = async (field: string, value: string) => {
    if (!value) return;
    try {
      await navigator.clipboard.writeText(value);
      setCopiedField(field);
      setTimeout(() => {
        if (isMountedRef.current) setCopiedField((prev) => (prev === field ? null : prev));
      }, 1800);
    } catch {
      // Clipboard may fail in constrained contexts
    }
  };

  const handleToggleRemoteMonitor = async (enabled: boolean) => {
    const prev = remoteMonitorEnabled;
    setRemoteMonitorEnabled(enabled);
    const parsedPort = Math.max(1024, Math.min(65535, Number.parseInt(remoteMonitorPort, 10) || 8765));
    const ok = await persistPartial({
      remote_monitor_enabled: enabled ? 'true' : 'false',
      remote_monitor_port: String(parsedPort),
    });
    if (!ok && isMountedRef.current) {
      setRemoteMonitorEnabled(prev);
      return;
    }
    await fetchRemoteInfo();
  };

  const handleRegenerateRemoteToken = async () => {
    setIsRegeneratingToken(true);
    setSaveError(null);
    try {
      const info = await apiPost<RemoteMonitorInfo>('/api/remote/regenerate-token');
      if (isMountedRef.current) {
        setRemoteInfo(info);
      }
    } catch (err) {
      const msg = err instanceof ApiError || err instanceof Error ? err.message : 'Failed to regenerate remote token.';
      if (isMountedRef.current) setSaveError(msg);
    } finally {
      if (isMountedRef.current) setIsRegeneratingToken(false);
    }
  };

  const handleTestDiscord = async () => {
    setIsTestingDiscord(true);
    setDiscordTestFeedback(null);
    setSaveError(null);
    try {
      const res = await apiPost<{ success: boolean; message: string }>('/api/remote/test-discord', {
        webhook_url: discordWebhookUrl.trim(),
        mention_user_id: discordMentionUserId.trim(),
      });
      if (isMountedRef.current) {
        setDiscordTestFeedback({ ok: true, message: res.message || 'Test notification sent to Discord.' });
      }
    } catch (err) {
      const msg = err instanceof ApiError || err instanceof Error ? err.message : 'Discord test failed.';
      if (isMountedRef.current) {
        setDiscordTestFeedback({ ok: false, message: msg });
      }
    } finally {
      if (isMountedRef.current) setIsTestingDiscord(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/80 backdrop-blur-sm animate-in fade-in duration-200"
      onClick={() => {
        if (!isModalBusy) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="settings-modal-title"
        onClick={(e) => e.stopPropagation()}
        className="bg-[#0b0b0c] border border-[#27272a] rounded w-full max-w-3xl max-h-[92vh] flex flex-col overflow-hidden"
      >
        {/* Header */}
        <div className="px-5 py-3.5 border-b border-[#27272a] flex items-center justify-between bg-[#0b0b0c]">
          <div>
            <div className="flex items-center space-x-2.5">
              <h3 id="settings-modal-title" className="text-base font-semibold text-[#ededed] tracking-tight">
                Clean Sync Configuration
              </h3>
            </div>
            <p className="text-xs text-[#8e8e98]">
              Configure local backup disks, Google Drive, Smart Upload pipeline, and rolling cache thresholds
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={isModalBusy}
            aria-label="Close settings modal"
            className="p-1.5 rounded text-[#8e8e98] hover:text-[#ededed] hover:bg-[#1c1c1f] transition-colors cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        {/* Validation Error Banner */}
        {saveError && (
          <div
            role="alert"
            className="mx-5 mt-4 p-3 rounded bg-[#121214] border border-[#e5484d]/50 text-[#ededed] text-xs flex items-start space-x-2"
          >
            <AlertCircle className="w-4 h-4 text-[#e5484d] shrink-0 mt-0.5" />
            <span className="flex-1">{saveError}</span>
            <button
              type="button"
              onClick={() => setSaveError(null)}
              aria-label="Dismiss settings error"
              className="text-[#8e8e98] hover:text-[#ededed] hover:bg-[#1c1c1f] p-1 rounded transition-colors cursor-pointer"
            >
              <X className="w-3.5 h-3.5" />
            </button>
          </div>
        )}

        {/* Content Body */}
        <div className="p-5 overflow-y-auto space-y-4 flex-1 text-xs">
          {/* Section 1: CFexpress Card Mount Point */}
          <div className="space-y-3 p-4 bg-[#121214] border border-[#27272a] rounded">
            <div className="flex items-center justify-between">
              <label
                htmlFor="cfx-mount-input"
                className="font-semibold uppercase tracking-wider text-[#ededed] flex items-center space-x-2 text-xs"
              >
                <HardDrive className="w-4 h-4 text-[#ededed]" />
                <span>CFexpress Card Mount Point</span>
              </label>
              {detectedDrives.length > 0 && (
                <span className="text-[11px] text-[#8e8e98]">
                  {detectedDrives.length} drive{detectedDrives.length === 1 ? '' : 's'} detected
                </span>
              )}
            </div>

            {detectedDrives.length > 0 && (
              <div className="flex flex-wrap gap-2">
                {detectedDrives.map((d) => {
                  const isBackupDrive =
                    Boolean(d.is_backup_dest) ||
                    localPaths.some((lp) => pathsOverlap(d.mountpoint, lp));
                  const isSelectedDrive = normalizePath(cfxPath) === normalizePath(d.mountpoint);
                  return (
                    <button
                      key={d.mountpoint}
                      type="button"
                      disabled={isBackupDrive}
                      onClick={() => void handleSelectCfx(d.mountpoint)}
                      title={
                        isBackupDrive
                          ? `${d.mountpoint} is configured as a Local Backup Disk and cannot be selected as a CFexpress card`
                          : `Select ${d.mountpoint} (${d.label || 'Drive'})`
                      }
                      className={`px-3 py-1.5 rounded text-xs font-medium border transition-colors flex items-center space-x-1.5 ${
                        isBackupDrive
                          ? 'bg-[#0b0b0c] border-[#27272a] text-[#71717a] opacity-60 cursor-not-allowed'
                          : isSelectedDrive
                          ? 'bg-[#1c1c1f] border-[#ededed] text-[#ededed] cursor-pointer'
                          : 'bg-[#0b0b0c] border-[#27272a] text-[#8e8e98] hover:bg-[#1c1c1f] hover:border-[#3f3f46] hover:text-[#ededed] cursor-pointer'
                      }`}
                    >
                      <span>{d.mountpoint}</span>
                      <span className="text-[10px] opacity-75">
                        ({isBackupDrive ? 'Backup Disk' : d.label || 'Drive'})
                      </span>
                      {d.has_dcim && (
                        <span className="w-1.5 h-1.5 rounded-full bg-[#4cc38a]" title="DCIM found" />
                      )}
                    </button>
                  );
                })}
              </div>
            )}

            <div className="flex items-center space-x-2">
              <input
                id="cfx-mount-input"
                type="text"
                value={cfxPath}
                onChange={(e) => setCfxPath(stripDoubleQuotes(e.target.value))}
                onPaste={(e) => {
                  e.preventDefault();
                  const text = cleanPathInput(e.clipboardData.getData('text'));
                  void commitCfxPath(text);
                }}
                onBlur={() => {
                  const cleaned = cleanPathInput(cfxPath);
                  if (cleaned !== cleanPathInput(settings.cfx_path || '')) {
                    void commitCfxPath(cleaned);
                  } else if (cleaned !== cfxPath) {
                    setCfxPath(cleaned);
                  }
                }}
                placeholder="e.g. E:\ or /Volumes/CANON_CFX"
                className="flex-1 bg-[#0b0b0c] border border-[#27272a] focus:border-[#3f3f46] rounded px-3.5 py-2 text-xs text-[#ededed] placeholder-[#71717a] focus:outline-none font-mono"
              />
              <button
                type="button"
                onClick={() => void handleBrowseCfx()}
                disabled={isBrowsingCfx}
                className="px-3.5 py-2 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-[#ededed] font-medium text-xs flex items-center space-x-1.5 transition-colors disabled:opacity-50 cursor-pointer"
              >
                {isBrowsingCfx ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[#ededed]" />
                ) : (
                  <FolderOpen className="w-3.5 h-3.5 text-[#8e8e98]" />
                )}
                <span>Browse...</span>
              </button>
            </div>
          </div>

          {/* Section 1b: Quick Dump / Staging Folders (Delayed Google Drive Upload) */}
          <div className="space-y-3 p-4 bg-[#121214] border border-[#27272a] rounded">
            <div className="flex items-center justify-between">
              <label
                htmlFor="staging-path-input"
                className="font-semibold uppercase tracking-wider text-[#ededed] flex items-center space-x-2 text-xs"
              >
                <FolderPlus className="w-4 h-4 text-[#d9a036]" />
                <span>Quick Dump / Staging Folders ({stagingPaths.length})</span>
              </label>
            </div>
            <p className="text-[11px] text-[#8e8e98]">
              Add one or more subfolders on D:\ (e.g. D:\QuickDump) to appear as quick-switch sources in the top bar for delayed Google Drive uploads.
            </p>
            {stagingPaths.length > 0 && (
              <div className="space-y-1.5">
                {stagingPaths.map((sp) => (
                  <div
                    key={sp}
                    className="flex items-center justify-between gap-2 px-3 py-2 rounded bg-[#0b0b0c] border border-[#27272a] text-xs font-mono"
                  >
                    <span className="truncate text-[#d9a036]" title={sp}>
                      {sp}
                    </span>
                    <button
                      type="button"
                      onClick={() => void handleRemoveStaging(sp)}
                      aria-label={`Remove ${sp}`}
                      className="text-[#71717a] hover:text-[#e5484d] p-1 rounded hover:bg-[#1c1c1f] transition-colors cursor-pointer shrink-0"
                    >
                      <Trash2 className="w-3.5 h-3.5" />
                    </button>
                  </div>
                ))}
              </div>
            )}
            <div className="flex items-center space-x-2">
              <input
                id="staging-path-input"
                type="text"
                value={newStagingPath}
                onChange={(e) => setNewStagingPath(stripDoubleQuotes(e.target.value))}
                onPaste={(e) => {
                  e.preventDefault();
                  setNewStagingPath(cleanPathInput(e.clipboardData.getData('text')));
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    void handleAddStagingManual();
                  }
                }}
                placeholder="e.g. D:\QuickDump"
                className="flex-1 bg-[#0b0b0c] border border-[#27272a] focus:border-[#3f3f46] rounded px-3.5 py-2 text-xs text-[#ededed] placeholder-[#71717a] focus:outline-none font-mono"
              />
              <button
                type="button"
                onClick={() => void handleAddStagingManual()}
                disabled={!newStagingPath.trim()}
                className="px-3.5 py-2 rounded bg-[#1c1c1f] hover:bg-[#27272a] border border-[#3f3f46] text-[#ededed] font-medium text-xs flex items-center space-x-1 transition-colors disabled:opacity-40 disabled:cursor-not-allowed cursor-pointer"
              >
                <Plus className="w-3.5 h-3.5 text-[#d9a036]" />
                <span>Add</span>
              </button>
              <button
                type="button"
                onClick={() => void handleBrowseStaging()}
                disabled={isBrowsingStaging}
                className="px-3.5 py-2 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-[#ededed] font-medium text-xs flex items-center space-x-1.5 transition-colors disabled:opacity-50 cursor-pointer"
              >
                {isBrowsingStaging ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[#d9a036]" />
                ) : (
                  <FolderOpen className="w-3.5 h-3.5 text-[#d9a036]" />
                )}
                <span>Browse...</span>
              </button>
            </div>
          </div>

          {/* Section 2: Multiple Local Backup Directories */}
          <div className="space-y-3 p-4 bg-[#121214] border border-[#27272a] rounded">
            <div className="flex items-center justify-between">
              <label
                htmlFor="new-local-path-input"
                className="font-semibold uppercase tracking-wider text-[#ededed] flex items-center space-x-2 text-xs"
              >
                <Folder className="w-4 h-4 text-[#60a5fa]" />
                <span>Local Backup Root Directories ({localPaths.length})</span>
              </label>
              <button
                type="button"
                disabled={isBusy || localPaths.length === 0}
                onClick={onScanLocalDir}
                className="text-[11px] text-[#60a5fa] hover:text-[#ededed] font-medium disabled:opacity-40 cursor-pointer transition-colors"
              >
                Index All Now
              </button>
            </div>
            <p className="text-[11px] text-[#8e8e98]">
              Add any number of local backup folders (e.g. NAS, external NVMe, internal drives). All subfolders are scanned recursively.
            </p>

            <div className="px-3.5 py-2.5 bg-[#0b0b0c] border border-[#27272a] rounded flex items-center justify-between gap-2 text-xs">
              <span className="text-[#8e8e98] font-medium flex items-center space-x-1.5 shrink-0">
                <Folder className="w-3.5 h-3.5 text-[#60a5fa]" />
                <span>Files from CFx are saved to:</span>
              </span>
              <span
                className="font-mono text-[#60a5fa] font-semibold truncate max-w-sm"
                title={localSavePath || localPaths[0] || 'No directory configured'}
              >
                {localSavePath || localPaths[0] || 'No local directory configured yet'}
              </span>
            </div>

            <div className="space-y-2">
              {localPaths.map((path, idx) => {
                const count = getNormalizedFolderCount(localFolderCounts, path);
                const isSaveDest =
                  normalizePath(path) === normalizePath(localSavePath || localPaths[0] || '');
                return (
                  <div
                    key={path}
                    className={`flex items-center justify-between px-3 py-2 rounded border font-mono text-xs transition-colors ${
                      isSaveDest
                        ? 'bg-[#1c1c1f] border-[#60a5fa]/60 text-[#ededed]'
                        : 'bg-[#0b0b0c] border-[#27272a] text-[#a1a1aa]'
                    }`}
                  >
                    <div className="flex items-center space-x-2 truncate flex-1 mr-2">
                      <span className="truncate">{path}</span>
                      <span
                        className={`text-[10px] px-2 py-0.5 rounded font-sans font-medium shrink-0 border bg-[#121214] border-[#27272a] ${
                          count && count > 0 ? 'text-[#60a5fa]' : 'text-[#71717a]'
                        }`}
                      >
                        {count !== undefined ? `${count.toLocaleString()} files` : '0 files'}
                      </span>
                      {isSaveDest && (
                        <span className="text-[10px] px-2 py-0.5 rounded font-sans font-semibold bg-[#0b0b0c] text-[#60a5fa] border border-[#60a5fa]/40 shrink-0">
                          Save Target
                        </span>
                      )}
                    </div>
                    <div className="flex items-center space-x-1 shrink-0">
                      {!isSaveDest && (
                        <button
                          type="button"
                          onClick={() => void handleSetLocalSavePath(path)}
                          className="px-2 py-1 rounded text-[10px] font-sans font-medium text-[#8e8e98] hover:text-[#ededed] hover:bg-[#1c1c1f] border border-transparent hover:border-[#3f3f46] transition-colors cursor-pointer"
                          title="Set this directory as the destination where 'Copy to Local' saves files"
                        >
                          Set as Save Target
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => void handleRemoveLocalPath(idx)}
                        aria-label={`Remove local backup path ${path}`}
                        className="p-1 rounded text-[#71717a] hover:text-[#e5484d] hover:bg-[#1c1c1f] transition-colors cursor-pointer"
                        title="Remove path"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                );
              })}
              {localPaths.length === 0 && (
                <p className="text-[11px] text-[#71717a] italic py-1">No local directories configured yet.</p>
              )}
            </div>

            <div className="flex items-center space-x-2">
              <input
                id="new-local-path-input"
                type="text"
                value={newLocalPath}
                onChange={(e) => setNewLocalPath(stripDoubleQuotes(e.target.value))}
                onPaste={(e) => {
                  e.preventDefault();
                  const text = cleanPathInput(e.clipboardData.getData('text'));
                  setNewLocalPath(text);
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    void handleAddLocalPath();
                  }
                }}
                placeholder="e.g. D:\PhotoBackup or /Volumes/Storage/2026_Photos"
                className="flex-1 bg-[#0b0b0c] border border-[#27272a] focus:border-[#3f3f46] rounded px-3.5 py-2 text-xs text-[#ededed] placeholder-[#71717a] focus:outline-none font-mono"
              />
              <button
                type="button"
                onClick={() => void handleBrowseLocal()}
                disabled={isBrowsingLocal}
                className="px-3.5 py-2 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-[#ededed] font-medium text-xs flex items-center space-x-1.5 transition-colors disabled:opacity-50 cursor-pointer"
                title="Select folder using Windows folder browser"
              >
                {isBrowsingLocal ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[#60a5fa]" />
                ) : (
                  <FolderOpen className="w-3.5 h-3.5 text-[#60a5fa]" />
                )}
                <span>Browse...</span>
              </button>
              <button
                type="button"
                onClick={() => void handleAddLocalPath()}
                className="px-3.5 py-2 rounded bg-[#1c1c1f] hover:bg-[#27272a] border border-[#3f3f46] text-[#ededed] font-medium text-xs flex items-center space-x-1 transition-colors cursor-pointer"
              >
                <Plus className="w-3.5 h-3.5 text-[#60a5fa]" />
                <span>Add Path</span>
              </button>
            </div>
          </div>

          {/* Section 3: Google Drive Cloud Index & Upload */}
          <div className="space-y-3.5 p-4 bg-[#121214] border border-[#27272a] rounded">
            <div className="flex items-center justify-between">
              <label
                htmlFor="new-gdrive-folder-input"
                className="font-semibold uppercase tracking-wider text-[#ededed] flex items-center space-x-2 text-xs"
              >
                <Cloud className="w-4 h-4 text-[#a78bfa]" />
                <span>Google Drive Cloud Index ({gdriveFolders.length} Folders)</span>
              </label>
              <button
                type="button"
                onClick={() => setShowDriveHelp((v) => !v)}
                className="text-[11px] text-[#a78bfa] hover:text-[#ededed] flex items-center space-x-1 cursor-pointer transition-colors"
              >
                <HelpCircle className="w-3.5 h-3.5" />
                <span>Setup Guide</span>
              </button>
            </div>

            <div className="px-3.5 py-2.5 bg-[#0b0b0c] border border-[#27272a] rounded flex items-center justify-between gap-2 text-xs">
              <span className="text-[#8e8e98] font-medium flex items-center space-x-1.5 shrink-0">
                <Cloud className="w-3.5 h-3.5 text-[#a78bfa]" />
                <span>Files from CFx are saved to:</span>
              </span>
              <span
                className="font-mono text-[#a78bfa] font-semibold truncate max-w-sm"
                title={
                  gdriveSaveFolder
                    ? `Folder ID: ${gdriveSaveFolder}`
                    : gdriveFolders[0]
                    ? `Folder ID: ${gdriveFolders[0]}`
                    : 'CFX Sync Backups (Default root folder)'
                }
              >
                {gdriveSaveFolder
                  ? `Folder: ${gdriveSaveFolder}`
                  : gdriveFolders[0]
                  ? `Folder: ${gdriveFolders[0]}`
                  : 'CFX Sync Backups (Default root folder)'}
              </span>
            </div>

            {/* OAuth Connection Status Box */}
            <div className="p-3.5 rounded bg-[#0b0b0c] border border-[#27272a] space-y-2.5">
              <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={`w-2 h-2 rounded-full ${
                        gdriveStatus?.authenticated ? 'bg-[#4cc38a]' : 'bg-[#d9a036]'
                      }`}
                    />
                    <span className="font-semibold text-[#ededed] text-xs">
                      {gdriveStatus?.authenticated
                        ? 'Google Drive Connected'
                        : 'Google Drive Not Connected'}
                    </span>
                    {gdriveStatus?.authenticated && gdriveStatus.user_email && (
                      <span className="px-2 py-0.5 rounded text-[11px] font-mono bg-[#121214] text-[#a78bfa] border border-[#27272a]">
                        {gdriveStatus.user_email}
                      </span>
                    )}
                  </div>
                  <p className="text-[11px] text-[#8e8e98] mt-1">
                    {gdriveStatus?.cached_files_count || 0} cloud files currently cached in local SQLite
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  {onImportCredentials && (
                    <button
                      type="button"
                      disabled={isAuthLoading}
                      onClick={() => void onImportCredentials()}
                      className="px-3 py-1.5 rounded bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] text-xs font-medium flex items-center space-x-1.5 border border-[#27272a] hover:border-[#3f3f46] disabled:opacity-50 cursor-pointer"
                      title="Import Google Cloud credentials.json into Clean Sync"
                    >
                      <Upload className="w-3.5 h-3.5 text-[#8e8e98]" />
                      <span>Import credentials.json</span>
                    </button>
                  )}
                  {gdriveStatus?.authenticated ? (
                    <>
                      <button
                        type="button"
                        disabled={isBusy || isAuthLoading}
                        onClick={onRefreshCloudIndex}
                        className="px-3 py-1.5 rounded bg-[#121214] hover:bg-[#1c1c1f] text-[#ededed] text-xs font-medium flex items-center space-x-1 border border-[#27272a] hover:border-[#3f3f46] disabled:opacity-50 cursor-pointer"
                      >
                        <RefreshCw className="w-3.5 h-3.5 text-[#a78bfa]" />
                        <span>Re-index</span>
                      </button>
                      <button
                        type="button"
                        disabled={isAuthLoading}
                        onClick={() => void handleDisconnect()}
                        className="px-3 py-1.5 rounded bg-[#121214] hover:bg-[#1c1c1f] text-[#e5484d] text-xs font-medium border border-[#27272a] hover:border-[#e5484d] disabled:opacity-50 cursor-pointer"
                      >
                        {isAuthLoading ? 'Disconnecting...' : 'Disconnect'}
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      onClick={() => void handleConnect()}
                      disabled={isAuthLoading || !gdriveStatus?.credentials_configured}
                      className={`px-3.5 py-1.5 rounded text-xs font-semibold flex items-center space-x-1.5 border ${
                        gdriveStatus?.credentials_configured
                          ? 'bg-[#ededed] hover:bg-white text-[#0b0b0c] border-[#ededed] cursor-pointer'
                          : 'bg-[#121214] text-[#71717a] border-[#27272a] cursor-not-allowed'
                      }`}
                    >
                      <span>{isAuthLoading ? 'Connecting...' : 'Authorize Google Drive'}</span>
                    </button>
                  )}
                </div>
              </div>

              {gdriveStatus?.authenticated && gdriveStatus.can_upload === false && (
                <div className="p-2.5 rounded bg-[#121214] border border-[#d9a036]/50 text-[#ededed] text-[11px] flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                  <span>
                    Current OAuth token has read-only scope (cannot upload new files). Re-authorize to grant upload permission.
                  </span>
                  <button
                    type="button"
                    disabled={isAuthLoading}
                    onClick={() => void handleConnect()}
                    className="px-3 py-1 rounded bg-[#1c1c1f] hover:bg-[#27272a] border border-[#d9a036]/60 text-[#d9a036] font-semibold shrink-0 cursor-pointer disabled:opacity-50"
                  >
                    {isAuthLoading ? 'Authorizing...' : 'Re-authorize'}
                  </button>
                </div>
              )}
            </div>

            <div className="space-y-2">
              <span className="text-[11px] text-[#8e8e98] block font-medium">
                Target Backup Folders / Shared Drives:
              </span>
              {gdriveFolders.map((folderId, idx) => {
                const count = gdriveFolderCounts[folderId];
                const isSaveDest = folderId === (gdriveSaveFolder || gdriveFolders[0]);
                return (
                  <div
                    key={folderId}
                    className={`flex items-center justify-between px-3 py-2 rounded border font-mono text-xs transition-colors ${
                      isSaveDest
                        ? 'bg-[#1c1c1f] border-[#a78bfa]/60 text-[#ededed]'
                        : 'bg-[#0b0b0c] border-[#27272a] text-[#a1a1aa]'
                    }`}
                  >
                    <div className="flex items-center space-x-2 truncate flex-1 mr-2">
                      <span className="truncate">{folderId}</span>
                      <span
                        className={`text-[10px] px-2 py-0.5 rounded font-sans font-medium shrink-0 border bg-[#121214] border-[#27272a] ${
                          count && count > 0 ? 'text-[#a78bfa]' : 'text-[#71717a]'
                        }`}
                      >
                        {count !== undefined ? `${count.toLocaleString()} files` : '0 files'}
                      </span>
                      {isSaveDest && (
                        <span className="text-[10px] px-2 py-0.5 rounded font-sans font-semibold bg-[#0b0b0c] text-[#a78bfa] border border-[#a78bfa]/40 shrink-0">
                          Save Target
                        </span>
                      )}
                    </div>
                    <div className="flex items-center space-x-1 shrink-0">
                      {!isSaveDest && (
                        <button
                          type="button"
                          onClick={() => void handleSetGdriveSaveFolder(folderId)}
                          className="px-2 py-1 rounded text-[10px] font-sans font-medium text-[#8e8e98] hover:text-[#ededed] hover:bg-[#1c1c1f] border border-transparent hover:border-[#3f3f46] transition-colors cursor-pointer"
                          title="Set this folder as the destination where 'Upload to Drive' saves files"
                        >
                          Set as Save Target
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={() => void handleRemoveGdriveFolder(idx)}
                        aria-label={`Remove Google Drive folder ${folderId}`}
                        className="p-1 rounded text-[#71717a] hover:text-[#e5484d] hover:bg-[#1c1c1f] transition-colors cursor-pointer"
                        title="Remove folder"
                      >
                        <Trash2 className="w-3.5 h-3.5" />
                      </button>
                    </div>
                  </div>
                );
              })}
              {gdriveFolders.length === 0 && (
                <p className="text-[11px] text-[#8e8e98] italic py-1">
                  Default: Automatically uploads into a folder named <strong className="text-[#ededed]">&ldquo;Clean Sync Backups&rdquo;</strong> (or existing &ldquo;CFX Sync Backups&rdquo;) in your Google Drive root.
                </p>
              )}
            </div>

            <div className="flex items-center space-x-2">
              <input
                id="new-gdrive-folder-input"
                type="text"
                value={newGdriveFolder}
                onChange={(e) => setNewGdriveFolder(stripDoubleQuotes(e.target.value))}
                onPaste={(e) => {
                  e.preventDefault();
                  const text = cleanPathInput(e.clipboardData.getData('text'));
                  setNewGdriveFolder(text);
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.preventDefault();
                    void handleAddGdriveFolder();
                  }
                }}
                placeholder="Paste folder ID or full URL: https://drive.google.com/drive/folders/..."
                className="flex-1 bg-[#0b0b0c] border border-[#27272a] focus:border-[#3f3f46] rounded px-3.5 py-2 text-xs text-[#ededed] placeholder-[#71717a] focus:outline-none font-mono"
              />
              <button
                type="button"
                onClick={() => void handleAddGdriveFolder()}
                className="px-3.5 py-2 rounded bg-[#1c1c1f] hover:bg-[#27272a] border border-[#3f3f46] text-[#ededed] font-medium text-xs flex items-center space-x-1 transition-colors cursor-pointer"
              >
                <Plus className="w-3.5 h-3.5 text-[#a78bfa]" />
                <span>Add Folder</span>
              </button>
            </div>

            <label className="flex items-start space-x-3 cursor-pointer pt-2 select-none">
              <input
                type="checkbox"
                checked={searchEntireDrive}
                onChange={(e) => void handleToggleSearchEntireDrive(e.target.checked)}
                className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#ededed] cursor-pointer"
              />
              <div>
                <span className="font-semibold text-[#ededed] block">
                  Search Entire Google Drive for matching camera files
                </span>
                <span className="text-[11px] text-[#8e8e98] block mt-0.5">
                  Queries all folders and shared drives for media extensions (.HIF, .HEIF, .CR3, .ARW, .JPG, .MP4, etc.) in addition to configured folders.
                </span>
              </div>
            </label>

            {showDriveHelp && (
              <div className="p-4 bg-[#0b0b0c] border border-[#27272a] rounded text-xs space-y-2 text-[#8e8e98]">
                <div className="font-semibold text-[#ededed] flex items-center space-x-1.5">
                  <FileCode className="w-4 h-4 text-[#a78bfa]" />
                  <span>Google Cloud Console Setup (Safe Non-Destructive Scopes):</span>
                </div>
                <ol className="list-decimal list-inside space-y-1 text-[11px] text-[#8e8e98]">
                  <li>In Google Cloud Console, enable <strong className="text-[#ededed]">Google Drive API</strong>.</li>
                  <li>Configure the <strong className="text-[#ededed]">OAuth consent screen</strong> (External, add your email as Test user).</li>
                  <li>Create Credentials &gt; OAuth client ID &gt; Application type: <strong className="text-[#ededed]">Desktop app</strong>.</li>
                  <li>Download the JSON, rename to <code className="bg-[#121214] border border-[#27272a] px-1.5 py-0.5 rounded text-[#a78bfa] font-mono">credentials.json</code>, and place it in <code className="bg-[#121214] border border-[#27272a] px-1.5 py-0.5 rounded text-[#a78bfa] font-mono">backend/</code>.</li>
                  <li>Click <strong className="text-[#ededed]">Authorize Google Drive</strong> above.</li>
                </ol>
              </div>
            )}
          </div>

          {/* Section 4: Matching Strictness Mode */}
          <div className="space-y-3 p-4 bg-[#121214] border border-[#27272a] rounded">
            <label className="font-semibold uppercase tracking-wider text-[#ededed] flex items-center space-x-2 text-xs">
              <Sliders className="w-4 h-4 text-[#60a5fa]" />
              <span>Matching Engine Strictness</span>
            </label>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-2 pt-1">
              <button
                type="button"
                onClick={() => void handleSelectMatchingStrictness('filename_only')}
                className={`p-3 rounded border text-left transition-colors cursor-pointer ${
                  matchingStrictness === 'filename_only'
                    ? 'bg-[#1c1c1f] border-[#ededed] text-[#ededed]'
                    : 'bg-[#0b0b0c] border-[#27272a] text-[#8e8e98] hover:border-[#3f3f46] hover:text-[#ededed]'
                }`}
              >
                <div className="flex items-center justify-between font-semibold text-xs">
                  <span>Filename Only</span>
                  {matchingStrictness === 'filename_only' && <CheckCircle className="w-3.5 h-3.5 text-[#4cc38a]" />}
                </div>
                <span className="text-[10px] text-[#8e8e98] font-mono block mt-0.5">Fastest</span>
                <p className="text-[10px] text-[#71717a] mt-1 leading-relaxed">
                  Matches case-insensitively by filename during scan. Card deletions still enforce live MD5 verification.
                </p>
              </button>

              <button
                type="button"
                onClick={() => void handleSelectMatchingStrictness('filename_and_size')}
                className={`p-3 rounded border text-left transition-colors cursor-pointer ${
                  matchingStrictness === 'filename_and_size'
                    ? 'bg-[#1c1c1f] border-[#ededed] text-[#ededed]'
                    : 'bg-[#0b0b0c] border-[#27272a] text-[#8e8e98] hover:border-[#3f3f46] hover:text-[#ededed]'
                }`}
              >
                <div className="flex items-center justify-between font-semibold text-xs">
                  <span>Filename + Size</span>
                  {matchingStrictness === 'filename_and_size' && <CheckCircle className="w-3.5 h-3.5 text-[#4cc38a]" />}
                </div>
                <span className="text-[10px] text-[#8e8e98] font-mono block mt-0.5">Strict Byte Size</span>
                <p className="text-[10px] text-[#71717a] mt-1 leading-relaxed">
                  Requires identical case-insensitive filename AND exact file size in bytes.
                </p>
              </button>

              <button
                type="button"
                onClick={() => void handleSelectMatchingStrictness('md5')}
                className={`p-3 rounded border text-left transition-colors cursor-pointer ${
                  matchingStrictness === 'md5'
                    ? 'bg-[#1c1c1f] border-[#ededed] text-[#ededed]'
                    : 'bg-[#0b0b0c] border-[#27272a] text-[#8e8e98] hover:border-[#3f3f46] hover:text-[#ededed]'
                }`}
              >
                <div className="flex items-center justify-between font-semibold text-xs">
                  <span>MD5 Checksum</span>
                  {matchingStrictness === 'md5' && <CheckCircle className="w-3.5 h-3.5 text-[#4cc38a]" />}
                </div>
                <span className="text-[10px] text-[#8e8e98] font-mono block mt-0.5">Cryptographic Integrity</span>
                <p className="text-[10px] text-[#71717a] mt-1 leading-relaxed">
                  Compares 100% cryptographic chunked MD5 hash against local files and Drive md5Checksum.
                </p>
              </button>
            </div>

            <label className="flex items-start space-x-3 cursor-pointer pt-2 select-none">
              <input
                type="checkbox"
                checked={stage2IntegrityEnabled || matchingStrictness === 'md5'}
                disabled={matchingStrictness === 'md5'}
                onChange={(e) => void handleToggleStage2Integrity(e.target.checked)}
                className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#ededed] cursor-pointer disabled:opacity-60"
              />
              <div>
                <span className="font-semibold text-[#ededed] block">
                  Compute Stage 2 MD5 checksums on card scan
                </span>
                <span className="text-[11px] text-[#8e8e98] block mt-0.5">
                  Pre-computes card file MD5 hashes during scan even when using Filename or Filename + Size matching.
                </span>
              </div>
            </label>
          </div>

          {/* Section 5: Smart Upload, Rolling Local Cache & DJI Previews */}
          <div className="space-y-3 p-4 bg-[#121214] border border-[#27272a] rounded">
            <div className="flex items-center justify-between">
              <span className="font-semibold uppercase tracking-wider text-[#ededed] flex items-center space-x-2 text-xs">
                <Zap className="w-4 h-4 text-[#4cc38a]" />
                <span>Smart Upload &amp; Rolling Cloud Cache</span>
              </span>
              <span className="text-[10px] px-2 py-0.5 rounded bg-[#0b0b0c] text-[#4cc38a] border border-[#27272a] font-medium">
                Zero-Loss Verified
              </span>
            </div>

            <div className="space-y-1.5">
              <span className="text-[11px] text-[#8e8e98] block">
                External source freeing during Smart Upload:
              </span>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-2">
                {([
                  {
                    id: 'cloud_verified',
                    label: 'Free After Cloud',
                    sub: 'Safest (Local + Cloud MD5)',
                    desc: 'Deletes source file only after both Local Backup and Google Drive verify matching MD5.',
                  },
                  {
                    id: 'after_local_copy',
                    label: 'Free Per File',
                    sub: 'Fastest Card Clear',
                    desc: 'Deletes each file from card right after atomic local copy + MD5 verification, then uploads from disk.',
                  },
                  {
                    id: 'never',
                    label: 'Keep Source',
                    sub: 'Read-Only Offload',
                    desc: 'Downloads locally and uploads to Google Drive without removing files from source.',
                  },
                ] as const).map((opt) => {
                  const active = smartDeleteMode === opt.id;
                  return (
                    <button
                      key={opt.id}
                      type="button"
                      onClick={() => {
                        setSmartDeleteMode(opt.id);
                        void persistPartial({ smart_delete_source_mode: opt.id });
                      }}
                      className={`p-3 rounded border text-left transition-colors cursor-pointer ${
                        active
                          ? 'bg-[#1c1c1f] border-[#ededed] text-[#ededed]'
                          : 'bg-[#0b0b0c] border-[#27272a] text-[#8e8e98] hover:border-[#3f3f46] hover:text-[#ededed]'
                      }`}
                    >
                      <div className="flex items-center justify-between font-semibold text-xs">
                        <span>{opt.label}</span>
                        {active && <CheckCircle className="w-3.5 h-3.5 text-[#4cc38a]" />}
                      </div>
                      <span className="text-[10px] text-[#8e8e98] font-mono block mt-0.5">{opt.sub}</span>
                      <p className="text-[10px] text-[#71717a] mt-1 leading-relaxed">{opt.desc}</p>
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="pt-2 border-t border-[#27272a] space-y-2.5">
              <label className="flex items-start space-x-3 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={localCacheMode}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setLocalCacheMode(checked);
                    void persistPartial({ local_cache_mode: checked ? 'true' : 'false' });
                  }}
                  className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#4cc38a] cursor-pointer"
                />
                <div className="flex-1">
                  <span className="font-semibold text-[#ededed] block">
                    Rolling Local Cloud Cache Mode
                  </span>
                  <span className="text-[11px] text-[#8e8e98] block mt-0.5">
                    When free disk space falls below the threshold, automatically delete oldest local files ONLY after live Google Drive MD5 + size verification.
                  </span>
                </div>
              </label>

              <div className="flex flex-wrap items-center justify-between gap-2 pl-7">
                <div className="flex items-center space-x-2">
                  <label htmlFor="local-cache-min-free-gb" className="text-[11px] text-[#8e8e98]">
                    Target min free local space (GB):
                  </label>
                  <input
                    id="local-cache-min-free-gb"
                    type="number"
                    min={1}
                    max={2000}
                    value={localCacheMinFreeGb}
                    onChange={(e) => setLocalCacheMinFreeGb(e.target.value)}
                    onBlur={() => {
                      const val = Math.max(1, Number.parseFloat(localCacheMinFreeGb) || 15);
                      setLocalCacheMinFreeGb(String(val));
                      void persistPartial({ local_cache_min_free_gb: String(val) });
                    }}
                    className="w-20 bg-[#0b0b0c] border border-[#27272a] focus:border-[#3f3f46] rounded px-2.5 py-1 text-xs font-mono text-[#ededed] focus:outline-none"
                  />
                </div>

                {onEvictLocalCache && (
                  <button
                    type="button"
                    disabled={isBusy || isEvictingCache}
                    onClick={() => void onEvictLocalCache(Math.max(1, Number.parseFloat(localCacheMinFreeGb) || 15))}
                    className="px-3 py-1.5 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#4cc38a] text-xs font-medium text-[#ededed] flex items-center space-x-1.5 transition-colors disabled:opacity-50 cursor-pointer"
                  >
                    {isEvictingCache ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin text-[#4cc38a]" />
                    ) : (
                      <Database className="w-3.5 h-3.5 text-[#4cc38a]" />
                    )}
                    <span>{isEvictingCache ? 'Verifying & Freeing...' : 'Verify & Free Cloud Cache Now'}</span>
                  </button>
                )}
              </div>

              <label className="flex items-start space-x-3 cursor-pointer pt-1 select-none">
                <input
                  type="checkbox"
                  checked={cleanLowresPreviews}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setCleanLowresPreviews(checked);
                    void persistPartial({ clean_lowres_previews: checked ? 'true' : 'false' });
                  }}
                  className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#ededed] cursor-pointer"
                />
                <div>
                  <span className="font-semibold text-[#ededed] block">
                    Automatically clean DJI low-res previews (.LRF, .LRV, .THM, .SCR)
                  </span>
                  <span className="text-[11px] text-[#8e8e98] block mt-0.5">
                    Deletes companion low-resolution preview files when original recordings are deleted after backup (never touches original MP4/WAV/RAW files).
                  </span>
                </div>
              </label>

              <label className="flex items-start space-x-3 cursor-pointer pt-1 select-none">
                <input
                  type="checkbox"
                  checked={perCameraRouting}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setPerCameraRouting(checked);
                    void persistPartial({ per_camera_routing: checked ? 'true' : 'false' });
                  }}
                  className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#ededed] cursor-pointer"
                />
                <div>
                  <span className="font-semibold text-[#ededed] block">
                    Per-Camera Subfolder Routing (Local &amp; Google Drive)
                  </span>
                  <span className="text-[11px] text-[#8e8e98] block mt-0.5">
                    Automatically isolates each card/device into its own named subfolder (e.g. OsmoNano, Canon_Camera) when copying locally and uploading to Google Drive.
                  </span>
                </div>
              </label>
            </div>
          </div>

          {/* Section 5b: Remote & Phone Monitoring (Tailscale & Discord) */}
          <div className="space-y-3 p-4 bg-[#121214] border border-[#27272a] rounded">
            <div className="flex items-center justify-between gap-2">
              <span className="font-semibold uppercase tracking-wider text-[#ededed] flex items-center space-x-2 text-xs">
                <Smartphone className="w-4 h-4 text-[#60a5fa]" />
                <span>Remote &amp; Phone Monitoring</span>
              </span>
              <span
                className={`text-[10px] px-2 py-0.5 rounded bg-[#0b0b0c] border border-[#27272a] font-medium flex items-center space-x-1 ${
                  remoteInfo?.running ? 'text-[#4cc38a]' : 'text-[#8e8e98]'
                }`}
              >
                <ShieldCheck className="w-3 h-3" />
                <span>
                  {remoteInfo?.running
                    ? `Read-Only: ${remoteInfo.bound_host}:${remoteInfo.port}`
                    : remoteMonitorEnabled
                    ? 'Starting...'
                    : 'Stopped'}
                </span>
              </span>
            </div>

            <div className="space-y-2.5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <label className="flex items-start space-x-3 cursor-pointer select-none flex-1 min-w-[220px]">
                  <input
                    type="checkbox"
                    checked={remoteMonitorEnabled}
                    onChange={(e) => void handleToggleRemoteMonitor(e.target.checked)}
                    className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#4cc38a] cursor-pointer"
                  />
                  <div>
                    <span className="font-semibold text-[#ededed] block">
                      Tailscale Phone Dashboard &amp; Bot Status API
                    </span>
                    <span className="text-[11px] text-[#8e8e98] block mt-0.5">
                      Exposes a read-only live progress view over Tailscale. Deletes and settings remain strictly locked to localhost.
                    </span>
                  </div>
                </label>

                <div className="flex items-center space-x-2">
                  <label htmlFor="remote-monitor-port" className="text-[11px] text-[#8e8e98]">
                    Port:
                  </label>
                  <input
                    id="remote-monitor-port"
                    type="number"
                    min={1024}
                    max={65535}
                    value={remoteMonitorPort}
                    onChange={(e) => setRemoteMonitorPort(e.target.value)}
                    onBlur={() => {
                      const clamped = Math.max(1024, Math.min(65535, Number.parseInt(remoteMonitorPort, 10) || 8765));
                      setRemoteMonitorPort(String(clamped));
                      void persistPartial({ remote_monitor_port: String(clamped) }).then(() => fetchRemoteInfo());
                    }}
                    className="w-20 bg-[#0b0b0c] border border-[#27272a] focus:border-[#3f3f46] rounded px-2.5 py-1 text-xs font-mono text-[#ededed] focus:outline-none"
                  />
                </div>
              </div>

              {remoteInfo?.last_error && (
                <div className="text-[11px] text-[#d9a036] bg-[#0b0b0c] border border-[#27272a] rounded px-3 py-1.5">
                  {remoteInfo.last_error}
                </div>
              )}

              {remoteInfo && (
                <div className="space-y-2 pl-7">
                  <div>
                    <span className="text-[10px] uppercase tracking-wider text-[#8e8e98] block mb-1">
                      Phone Bookmark URL (includes read-only token)
                    </span>
                    <div className="flex items-center space-x-2">
                      <input
                        type="text"
                        readOnly
                        value={remoteInfo.mobile_url}
                        className="flex-1 bg-[#0b0b0c] border border-[#27272a] rounded px-3 py-1.5 text-[11px] font-mono text-[#ededed] focus:outline-none"
                      />
                      <button
                        type="button"
                        onClick={() => void handleCopyText('mobile_url', remoteInfo.mobile_url)}
                        className="px-2.5 py-1.5 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-xs text-[#ededed] flex items-center space-x-1 transition-colors cursor-pointer"
                        title="Copy Phone URL"
                      >
                        {copiedField === 'mobile_url' ? (
                          <Check className="w-3.5 h-3.5 text-[#4cc38a]" />
                        ) : (
                          <Copy className="w-3.5 h-3.5 text-[#8e8e98]" />
                        )}
                        <span>{copiedField === 'mobile_url' ? 'Copied' : 'Copy'}</span>
                      </button>
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                    <div className="flex items-center space-x-2 text-[#8e8e98] font-mono">
                      <span>Status Token:</span>
                      <button
                        type="button"
                        onClick={() => void handleCopyText('token', remoteInfo.token)}
                        className="px-2 py-0.5 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] text-[#ededed] flex items-center space-x-1 cursor-pointer"
                        title="Copy Remote Status Token for Discord bot"
                      >
                        <span>{remoteInfo.token ? `${remoteInfo.token.slice(0, 8)}...` : '—'}</span>
                        {copiedField === 'token' ? (
                          <Check className="w-3 h-3 text-[#4cc38a]" />
                        ) : (
                          <Copy className="w-3 h-3 text-[#8e8e98]" />
                        )}
                      </button>
                    </div>
                    <button
                      type="button"
                      disabled={isRegeneratingToken}
                      onClick={() => void handleRegenerateRemoteToken()}
                      className="px-2.5 py-1 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-[11px] text-[#ededed] flex items-center space-x-1 transition-colors disabled:opacity-50 cursor-pointer"
                    >
                      <RefreshCw className={`w-3 h-3 ${isRegeneratingToken ? 'animate-spin' : ''}`} />
                      <span>Regenerate Token</span>
                    </button>
                  </div>
                </div>
              )}
            </div>

            <div className="pt-3 border-t border-[#27272a] space-y-2.5">
              <label className="flex items-start space-x-3 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={discordNotifyEnabled}
                  onChange={(e) => {
                    const checked = e.target.checked;
                    setDiscordNotifyEnabled(checked);
                    void persistPartial({ discord_notify_enabled: checked ? 'true' : 'false' });
                  }}
                  className="w-4 h-4 mt-0.5 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#a78bfa] cursor-pointer"
                />
                <div>
                  <span className="font-semibold text-[#ededed] block">
                    Discord Live-Editing Progress Embeds
                  </span>
                  <span className="text-[11px] text-[#8e8e98] block mt-0.5">
                    Posts one Discord embed per transfer and edits it live with speed, %, and ETA until finished.
                  </span>
                </div>
              </label>

              <div className="space-y-2 pl-7">
                <div className="flex items-center space-x-2">
                  <input
                    type={showWebhookUrl ? 'text' : 'password'}
                    value={discordWebhookUrl}
                    onChange={(e) => setDiscordWebhookUrl(e.target.value)}
                    onBlur={() => void persistPartial({ discord_webhook_url: discordWebhookUrl.trim() })}
                    placeholder="https://discord.com/api/webhooks/..."
                    aria-label="Discord Webhook URL"
                    className="flex-1 bg-[#0b0b0c] border border-[#27272a] focus:border-[#3f3f46] rounded px-3 py-1.5 text-xs font-mono text-[#ededed] placeholder-[#71717a] focus:outline-none"
                  />
                  <button
                    type="button"
                    onClick={() => setShowWebhookUrl((s) => !s)}
                    className="p-1.5 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] text-[#8e8e98] hover:text-[#ededed] cursor-pointer"
                    title={showWebhookUrl ? 'Hide Webhook URL' : 'Show Webhook URL'}
                  >
                    {showWebhookUrl ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                  </button>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="text"
                    value={discordMentionUserId}
                    onChange={(e) => setDiscordMentionUserId(e.target.value)}
                    onBlur={() => void persistPartial({ discord_mention_user_id: discordMentionUserId.trim() })}
                    placeholder="Optional Discord User ID to ping on finish (e.g. 123456789012345678)"
                    aria-label="Discord Mention User ID"
                    className="flex-1 min-w-[210px] bg-[#0b0b0c] border border-[#27272a] focus:border-[#3f3f46] rounded px-3 py-1.5 text-xs font-mono text-[#ededed] placeholder-[#71717a] focus:outline-none"
                  />
                  <button
                    type="button"
                    disabled={isTestingDiscord || !discordWebhookUrl.trim()}
                    onClick={() => void handleTestDiscord()}
                    className="px-3 py-1.5 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#a78bfa] text-xs font-medium text-[#ededed] flex items-center space-x-1.5 transition-colors disabled:opacity-50 cursor-pointer"
                  >
                    {isTestingDiscord ? (
                      <Loader2 className="w-3.5 h-3.5 animate-spin text-[#a78bfa]" />
                    ) : (
                      <Send className="w-3.5 h-3.5 text-[#a78bfa]" />
                    )}
                    <span>{isTestingDiscord ? 'Sending...' : 'Send Test Embed'}</span>
                  </button>
                </div>

                {discordTestFeedback && (
                  <p className={`text-[11px] ${discordTestFeedback.ok ? 'text-[#4cc38a]' : 'text-[#e05a47]'}`}>
                    {discordTestFeedback.message}
                  </p>
                )}
              </div>
            </div>
          </div>

          {/* Section 6: Demo Mode & Simulation */}
          {onGenerateMock && (
            <div className="space-y-3 p-4 bg-[#121214] border border-[#27272a] rounded">
              <div className="flex items-center justify-between">
                <span className="font-semibold uppercase tracking-wider text-[#ededed] flex items-center space-x-2 text-xs">
                  <Sparkles className="w-4 h-4 text-[#d9a036]" />
                  <span>Demo Mode &amp; Simulation</span>
                </span>
                <span className="text-[10px] px-2 py-0.5 rounded bg-[#0b0b0c] text-[#d9a036] border border-[#27272a] font-medium">
                  Testing
                </span>
              </div>
              <p className="text-[11px] text-[#8e8e98] leading-relaxed">
                Populate a simulated storage card with sample camera RAW files (.CR3, .ARW) and 4K videos (.MP4) to explore matching algorithms and transfer graphs.
              </p>
              <button
                type="button"
                onClick={() => void handleMockClick()}
                disabled={isMockLoading || isBusy}
                className="px-3.5 py-2 rounded bg-[#0b0b0c] hover:bg-[#1c1c1f] border border-[#27272a] hover:border-[#3f3f46] text-[#ededed] text-xs font-medium flex items-center space-x-2 transition-colors disabled:opacity-50 disabled:cursor-not-allowed cursor-pointer"
              >
                {isMockLoading ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin text-[#d9a036]" />
                ) : (
                  <FolderPlus className="w-3.5 h-3.5 text-[#d9a036]" />
                )}
                <span>{isMockLoading ? 'Generating Mock Media...' : 'Load Demo Card (Mock CFx)'}</span>
              </button>
            </div>
          )}

          {/* Section 7: Preferences */}
          <div className="pt-2 border-t border-[#27272a]">
            <label className="flex items-center space-x-3 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={autoScan}
                onChange={(e) => void handleToggleAutoScan(e.target.checked)}
                className="w-4 h-4 rounded bg-[#0b0b0c] border-[#3f3f46] text-[#ededed] cursor-pointer"
              />
              <span className="text-[#ededed]">
                Auto-scan external source immediately when plugged in
              </span>
            </label>
          </div>
        </div>

        {/* Footer */}
        <div className="px-5 py-3.5 border-t border-[#27272a] bg-[#0b0b0c] flex items-center justify-between">
          <div className="flex items-center space-x-1.5 text-[11px] text-[#4cc38a]">
            <CheckCircle className="w-3.5 h-3.5" />
            <span>Settings saved automatically to disk</span>
          </div>
          <div className="flex items-center space-x-3">
            <button
              type="button"
              onClick={() => void handleSave()}
              disabled={isSaving}
              className="flex items-center space-x-1.5 px-5 py-2 rounded text-xs font-semibold bg-[#ededed] hover:bg-white text-[#0b0b0c] border border-[#ededed] transition-colors disabled:opacity-50 cursor-pointer"
            >
              <Save className="w-3.5 h-3.5" />
              <span>{isSaving ? 'Saving...' : 'Done'}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
