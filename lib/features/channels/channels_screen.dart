import '../../data/services/public_inventory_policy.dart';
import '../account/account_button.dart';
import '../../core/user_source_policy.dart';
import '../providers/add_provider_dialog.dart';
import '../player/bobtv_video.dart';
import '../../core/server_image.dart';
import '../../core/i18n/language_menu.dart';
import 'dart:async';
import 'dart:convert';
import 'dart:io' show Directory, File, FileMode, Platform;
import 'dart:ui' as ui;

import 'package:drift/drift.dart' show Value;
import 'package:file_picker/file_picker.dart';
import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart'
    show listEquals, setEquals, defaultTargetPlatform;
import 'package:flutter/services.dart';

import 'package:shared_preferences/shared_preferences.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';
import 'package:media_kit/media_kit.dart' show Player;
import 'package:media_kit_video/media_kit_video.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../app/bobtv_palette.dart';
import '../../core/countdown_snackbar.dart';
import '../../core/app_diagnostics.dart';
import '../../core/app_version.dart';
import '../../core/platform_info.dart';
import '../../core/player_resources.dart';
import '../../core/tablet_presentation.dart';
import '../../core/weather_clock_widget.dart';
import '../../data/datasources/local/database.dart' as db;
import '../../data/datasources/remote/tmdb_client.dart';
import '../../data/services/channel_category_classifier.dart';
import '../../data/services/manual_channel_category.dart';
import 'channel_category_picker.dart';
import 'channel_merge_dialog.dart';
import 'channel_route_transfer_dialog.dart';
import 'channel_favorites.dart';
import '../../data/services/channel_route_transfer.dart';
import '../../data/services/route_identity.dart';
import '../../data/services/channel_merge.dart';
import 'channel_catalog_status.dart';
import 'manual_category_move.dart';
import '../../data/services/server_task_client.dart';
import '../../data/services/channel_route_recovery_service.dart';
import '../../data/services/bobtv_community_service.dart';
import '../../data/services/epg_refresh_service.dart';
import '../../data/services/epg_ui_refresh.dart';
import '../../data/models/server_epg_snapshot.dart';
import '../../data/services/playlist_epg_sources.dart';
import '../../data/services/stream_alternatives_service.dart';
import '../../data/services/category_load_cache.dart';
import '../../app/server_epg_runtime_host.dart';
import '../../data/services/server_epg_runtime.dart';
import '../../data/services/manual_route_cycle.dart';
import '../../data/services/channel_name_normalizer.dart';
import '../../data/services/channel_presentation_identity.dart';
import '../../data/services/source_visibility.dart';
import '../../data/services/website_channel_catalog_service.dart';
import '../../data/services/desktop_update_service.dart';
import 'desktop_update_badge.dart';
import 'adaptive_home_toolbar.dart';
import 'compact_category_row.dart';
import 'simple_home_content.dart';
import 'mobile_channel_home.dart';
import 'touch_action_sheet.dart';
import '../player/playback_capture.dart';
import 'simple_channel_panel_frame.dart';
import '../player/player_service.dart';
import '../player/player_presentation_buttons.dart';
import '../player/radio_playback_surface.dart';
import '../player/alternative_preview_overlay.dart';
import '../player/stream_info_badges.dart';
import '../player/subtitle_picker.dart';
import '../providers/provider_manager.dart';
import '../providers/source_maintenance_coordinator.dart';
import '../shows/shows_providers.dart';
import 'channel_debug_dialog.dart';
import 'channel_list_identity.dart';
import 'channel_startup_progress.dart';
import 'channel_programme_preview.dart';
import 'channel_programme_status.dart';
import 'channel_programme_strip.dart';
import 'inline_expanded_channel_grid.dart';
import 'channel_card_feedback.dart';
import 'channel_epg_badge.dart';
import '../guide/epg_sync_notice.dart';
import 'channel_card_playback_binding.dart';
import 'radio_card_spectrum.dart';
import 'shared_sync_badge.dart';
import 'simple_channel_panel_header.dart';
import '../player/desktop_exit_button.dart';
import '../../core/i18n/app_language.dart';

class ChannelsScreen extends ConsumerStatefulWidget {
  const ChannelsScreen({super.key});

  @override
  ConsumerState<ChannelsScreen> createState() => _ChannelsScreenState();
}

typedef _CategorySnapshot = ({
  List<db.Channel> channels,
  ChannelIndexMetadata metadata,
  Map<String, List<String>> groups,
});

class _ChannelsScreenState extends ConsumerState<ChannelsScreen> {
  Map<String, String> _presentationKeys = {};
  Map<String, List<String>> _catalogCategoryGroups = {};
  bool _initialLoadDone = false;
  bool _initialCategoryReady = false;
  bool _playerRouteOpen = false;
  late final ChannelProgrammePreview _inlineProgrammePreview;
  final _inlineProgrammeStripKey = GlobalKey();
  String? _lastVisibleProgrammeChannel;
  bool _startupHealthScheduled = false;
  String _loadStatus = '';
  List<Object?> _loadStatusArgs = const [];
  bool _epgLoading = false;
  EpgUiRefresh? _epgUiRefresh, _programmeArrivals;
  int _epgDataLoadGeneration = 0;
  int _nowPlayingLoadGeneration = 0;
  List<db.Channel> _allChannels = [];
  List<db.Channel> _filteredChannels = [];
  final Map<String, String> _automaticKeyByChannelId = {};
  Map<String, String> _channelMergeIds = {};
  final Map<String, List<String>> _automaticUrlsByKey = {};
  final Map<String, Set<String>> _automaticUrlSetsByKey = {};
  Map<String, int> _verifiedRouteCounts = {};
  Set<String> _verifiedRouteUrls = {};
  bool _routeAvailabilityLoading = false;
  int _availabilityRevision = 0;
  final Map<String, String> _cardRouteSelection = {};
  final ManualRouteCycle _manualRouteCycle = ManualRouteCycle();
  late final ChannelRouteRecoveryService _routeRecovery;
  int? _recoverySelectionGeneration;
  String? _recoveryLocalChannelId;
  List<String> _groups = List.of(ChannelCategoryClassifier.categories);
  List<String> _structuredCategoryGroups = [];
  String _selectedGroup = '央视';
  String _selectedInternationalCountry = '';
  String _selectedInternationalGenre = '全部';
  String _selectedInternationalMedia = '电视';
  List<String> _internationalCountries = [];
  Map<String, int> _internationalCountryCounts = {};
  List<String> _pinnedInternationalCountries = [];
  Map<String, ChannelCategoryDestination> _manualCategories = {};
  final Map<String, ChannelCategoryDestination> _pendingManualCategories = {};
  Future<void> _manualCategorySaveQueue = Future<void>.value();
  static const _simpleMode = true;
  Set<String> _userSourceIds = {};
  bool _sharedCatalogAvailable = false;
  bool _showUnavailableSources = true;
  static const _pinnedCountriesPreferenceKey = 'bobtv_pinned_countries';
  static const _lastCountryPreferenceKey = 'bobtv_last_international_country';
  String _searchQuery = '';
  // _showSearch removed — search bar is always visible in the top navbar
  int _selectedIndex = -1;
  String? _pendingChannelId;
  String? _preparedChannelId;
  int _channelSelectionGeneration = 0;
  String? _pendingAutoplayGroup;
  db.Channel? _previewChannel;
  List<db.EpgProgramme> _nowPlaying = [];

  /// Maps channel ID → mapped EPG channel ID (from epg_mappings table)
  Map<String, String> _epgMappings = {};

  /// Maps channel ID → user-set vanity name (original name preserved in DB)
  Map<String, String> _vanityNames = {};
  Set<String> _validEpgChannelIds = {};
  Map<String, DateTime> _epgProgrammeEnds = {};
  Map<String, String> _rawToPrefixedEpg = {}; // XMLTV channelId → prefixed id
  Map<String, String> _epgNameToId =
      {}; // normalized EPG displayName → prefixed id
  Map<String, String> _epgSportsServiceById = {};
  Map<String, String> _epgCallSignToId =
      {}; // call sign (e.g. WABC) → prefixed id
  bool _showGuideView = true;
  final _searchController = TextEditingController();
  final _searchFocusNode = FocusNode();
  List<String> _searchHistory = [];
  static const _kSearchHistory = 'search_history';
  static const _kMaxSearchHistory = 20;
  final _channelListController = ScrollController();
  late final ScrollController _guideScrollController;
  final _guideVerticalController = ScrollController();
  Timer? _guideIdleTimer;
  DateTime? _guideDayStart; // stored for snap-back calculation
  Timer? _searchDebounce;

  // Overlay state
  bool _showOverlay = false;
  // _showDebugOverlay removed — debug info is now a dialog
  Timer? _overlayTimer;
  Listenable? _catalogListenable;
  Timer? _nowPlayingTimer;
  final _focusNode = FocusNode();

  // Volume state
  double _volume = 100.0;
  double _preMuteVolume = 100.0;
  bool _showVolumeOverlay = false;
  Timer? _volumeOverlayTimer;
  StreamSubscription<double>? _volumeSubscription;
  StreamSubscription<bool>? _playingSubscription;
  StreamSubscription<String?>? _epgRouteSubscription;
  StreamSubscription<Player>? _activePlayerSubscription;

  // Last channel for back/forth toggle (not a full history stack)
  String? _previousChannelId;

  // Sidebar state
  bool _sidebarExpanded = true;
  Set<String> _expandedSections = {'groups', 'china', 'regions'};
  final _sidebarSearchController = TextEditingController();
  final _sidebarFocusNode = FocusScopeNode(debugLabel: 'sidebar');
  final _sidebarAllItemFocusNode = FocusNode(debugLabel: 'sidebar-all');
  final _firstChannelFocusNode = FocusNode(debugLabel: 'channel-first');
  String _sidebarSearchQuery = '';

  StreamSubscription<List<db.Provider>>? _providersSub;
  StreamSubscription<void>? _channelsSub;
  StreamSubscription<List<db.FavoriteList>>? _favoriteListsSub;
  StreamSubscription<List<db.FavoriteListChannel>>? _favoriteMembersSub;
  Timer? _favoritesReloadTimer;

  // Provider list for sidebar
  List<db.Provider> _providers = [];
  bool _channelLoadInProgress = false;
  bool _channelReloadQueued = false;
  bool _categoryLoading = false;
  Object? _categoryLoadError;
  int _categoryLoadGeneration = 0;
  final _categoryCache = CategoryLoadCache<_CategorySnapshot>();
  final _countryCache = CategoryLoadCache<Map<String, int>>(capacity: 2);
  Timer? _catalogReloadTimer;
  // Favorite lists state
  List<db.FavoriteList> _favoriteLists = [];
  Set<String> _favoritedChannelIds = {};
  final Set<String> _favoriteActionsPending = {};

  // Multi-select mode for failover group creation
  bool _multiSelectMode = false;
  Set<String> _multiSelectedChannelIds = {};
  // Long-press timer for TV remote multi-select (CENTER held >600ms)
  Timer? _longPressTimer;
  String? _longPressChannelId;

  // Failover groups state
  List<db.FailoverGroup> _failoverGroups = [];

  /// groupId → ordered list of channel IDs
  Map<int, List<String>> _failoverGroupMembers = {};

  /// channelId → list of group memberships (for fast player lookup)
  Map<String, List<db.FailoverGroupMembership>> _failoverGroupIndex = {};
  final Set<int> _expandedFailoverGroups = {};
  bool _lastClickShift = false;

  // Time format
  bool _use24HourTime = false;
  static const _kUse24HourTime = 'use_24_hour_time';

  // Per-channel EPG timeshift in hours
  final Map<String, int> _epgTimeshifts = {};
  static const _kEpgTimeshifts = 'epg_timeshifts';

  // IMDB ID cache: show title → IMDB ID (null = lookup in progress/failed)
  final Map<String, String?> _imdbIdCache = {};

  // Persistence keys
  static const _kLastChannelId = 'last_channel_id';
  static const _kLastGroup = 'last_group';
  bool _hideIpv6Sources = false;

  @override
  void initState() {
    super.initState();
    _inlineProgrammePreview = ChannelProgrammePreview(
      load: (epgId, at, limit) => ref
          .read(databaseProvider)
          .getUpcomingProgrammes(epgChannelId: epgId, at: at, limit: limit),
      resolve: (id, fallback) async {
        final index = ChannelListIdentity.indexOf(
          _filteredChannels,
          id,
          (c) => c.id,
        );
        return resolveLiveEpgId(
          ref.read(databaseProvider),
          channelId: id,
          providerId: index < 0 ? null : _filteredChannels[index].providerId,
          actualStreamUrl:
              ref.read(playerServiceProvider).currentChannelId == id
              ? ref.read(playerServiceProvider).currentUrl
              : null,
          fallbackId: null,
        );
      },
      onError: (error, stack) => AppDiagnostics.instance.recordError(
        'inline_channel_epg',
        error,
        stack,
      ),
    )..addListener(_onInlineProgrammeChanged);
    _epgRouteSubscription = ref
        .read(playerServiceProvider)
        .currentUrlStream
        .listen((_) {
          if (!mounted) return;
          _syncActiveChannelAfterPlayerReturn();
          _refreshInlineProgrammeStrip(forceRefresh: true);
        });
    _guideScrollController = ScrollController();
    _catalogListenable = ref.read(providerManagerProvider).regionalCatalog;
    _catalogListenable!.addListener(_regionalCatalogChanged);
    _loadChannels();
    unawaited(ref.read(bobTvCommunityProvider).start());
    _ensureEpgSources();
    _loadSearchHistory();
    // Auto-failover toast
    final ps = ref.read(playerServiceProvider);
    _activePlayerSubscription = ps.activePlayerStream.listen(_bindVolumePlayer);
    _bindVolumePlayer(ps.player);
    ps.onFailover = (message) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(AppMessages.text(context, message)),
            duration: const Duration(seconds: 3),
            behavior: SnackBarBehavior.floating,
            width: 250,
          ),
        );
      }
    };
    _routeRecovery = ChannelRouteRecoveryService(
      submit: (id, url) =>
          ref.read(serverTaskClientProvider).submit('recover', [
            {'channelId': id, 'failedUrl': url},
          ]),
      result: (id) => ref.read(serverTaskClientProvider).result(id),
      syncCatalog: () async {
        await ref
            .read(sourceMaintenanceCoordinatorProvider)
            .websiteCatalog
            .sync();
      },
      readRoutes: (id) async => [
        for (final route
            in await ref
                .read(databaseProvider)
                .publicRoutesForCatalogChannel(id))
          RecoveryRoute(route.id, route.streamUrl),
      ],
      onAvailable: _retryRecoveredChannel,
      onStatus: (state, retry) {
        if (!mounted) return;
        final stage = switch (state) {
          'no_candidates' => '服务器暂未找到替补线路，将继续重查',
          'needs_review' => '候选线路正在核实频道身份和使用许可',
          'unavailable' => '补源服务暂不可达，将保留缓存并重试',
          'deferred' => '服务器补源已退避，稍后重查',
          _ => '服务器正在查找替补线路，找到后自动同步',
        };
        ps.routeSearchProgress.value = RouteSearchProgress(
          stage: stage,
          index: 0,
          total: 0,
          active: false,
          background: true,
        );
      },
    );
    ps.onSourcesExhausted = (_) {
      if (!mounted) return;
      final channel = _allChannels
          .where((c) => c.id == ps.currentChannelId)
          .firstOrNull;
      if (channel != null)
        unawaited(_recoverChannelSources(channel, failedUrl: ps.currentUrl));
    };
    // Watch providers table — reload when providers or channels change
    final database = ref.read(databaseProvider);
    _epgUiRefresh = EpgUiRefresh(
      database.watchEpgChanges(),
      () async {
        if (!mounted) return;
        await _loadEpgData(database, _allChannels, _favoritedChannelIds);
        if (mounted) await _refreshNowPlaying();
      },
      onError: (error, stack) => AppDiagnostics.instance.recordError(
        'channel_epg_hot_refresh',
        error,
        stack,
      ),
    );
    _programmeArrivals = EpgUiRefresh(
      database.programmeArrivals.map((_) {}),
      () async {
        if (!mounted) return;
        final ends = await database.getServerGuideEnds();
        if (!mounted) return;
        _epgProgrammeEnds = {..._epgProgrammeEnds, ...ends};
        await _refreshNowPlaying();
        // Without a mapped channel in view the call above changes nothing.
        if (mounted) setState(() {});
      },
      onError: (error, stack) => AppDiagnostics.instance.recordError(
        'channel_programme_arrival',
        error,
        stack,
      ),
    );
    void debouncedReload() {
      _categoryCache.invalidate();
      _countryCache.invalidate();
      _catalogReloadTimer?.cancel();
      _catalogReloadTimer = Timer(const Duration(milliseconds: 500), () {
        if (mounted) _loadChannels();
      });
    }

    _providersSub = database
        .select(database.providers)
        .watch()
        .skip(1)
        .listen((_) => debouncedReload());
    _channelsSub = database.watchChannelChanges().listen(
      (_) => debouncedReload(),
    );
    void reloadFavorites() {
      _favoritesReloadTimer?.cancel();
      _favoritesReloadTimer = Timer(const Duration(milliseconds: 120), () {
        unawaited(_reloadFavoriteSelections());
      });
    }

    _favoriteListsSub = database
        .select(database.favoriteLists)
        .watch()
        .skip(1)
        .listen((_) => reloadFavorites());
    _favoriteMembersSub = database
        .select(database.favoriteListChannels)
        .watch()
        .skip(1)
        .listen((_) => reloadFavorites());
    ref.read(sourceMaintenanceCoordinatorProvider);
    // Refresh now-playing every 60 seconds so the info panel stays current
    _nowPlayingTimer = Timer.periodic(
      const Duration(seconds: 60),
      (_) => _refreshNowPlaying(),
    );
  }

  Future<void> _reloadFavoriteSelections() async {
    if (!mounted) return;
    try {
      final database = ref.read(databaseProvider);
      final lists = await database.getAllFavoriteLists();
      final ids = await database.getAllFavoritedChannelIds(reconcile: false);
      if (!mounted) return;
      if (listEquals(lists, _favoriteLists) &&
          setEquals(ids, _favoritedChannelIds))
        return;
      _categoryCache.invalidate();
      setState(() {
        _favoriteLists = lists;
        _favoritedChannelIds = ids;
        if (_selectedGroup.startsWith('fav:') &&
            !lists.any((list) => 'fav:${list.id}' == _selectedGroup)) {
          _selectedGroup = 'Favorites';
        }
        _applyFilters();
      });
      if (_selectedGroup == 'Favorites' || _selectedGroup.startsWith('fav:')) {
        await _loadGroupChannels(_selectedGroup, preserveScroll: true);
      }
    } catch (error) {
      if (mounted) {
        AppDiagnostics.instance.log('favorite_selection_reload_failed', {
          'type': error.runtimeType.toString(),
        });
      }
    }
  }

  Future<void> _refreshNowPlaying() async {
    final generation = ++_nowPlayingLoadGeneration;
    if (!mounted) return;
    _refreshInlineProgrammeStrip(forceRefresh: true);
    final database = ref.read(databaseProvider);
    // Collect EPG channel IDs for all favorited channels + their failover alts
    final epgChannelIds = <String>{};
    final favChannels = _allChannels.where(
      (c) => _favoritedChannelIds.contains(c.id),
    );
    for (final c in favChannels) {
      final epgId = _getEpgId(c);
      if (epgId != null) epgChannelIds.add(epgId);
    }
    // Also include any currently filtered channels (e.g. failover alts in view)
    for (final c in _filteredChannels) {
      final epgId = _getEpgId(c);
      if (epgId != null) epgChannelIds.add(epgId);
    }
    if (epgChannelIds.isEmpty) return;
    final maxShift = _epgTimeshifts.values.fold<int>(
      0,
      (m, v) => v.abs() > m ? v.abs() : m,
    );
    final now = DateTime.now();
    final nowPlaying = maxShift > 0
        ? await database.getNowPlayingWindow(
            epgChannelIds.toList(),
            now.subtract(Duration(hours: maxShift + 1)),
            now.add(Duration(hours: maxShift + 1)),
          )
        : await database.getNowPlaying(epgChannelIds.toList());
    if (!mounted || generation != _nowPlayingLoadGeneration) return;
    setState(() {
      _nowPlaying = nowPlaying;
    });
  }

  /// Normalize a channel/EPG display name for fuzzy EPG matching.
  /// Strips country tags, quality tags, provider prefixes, call signs in parens.
  static String _normalizeForEpgMatch(String name) {
    return ChannelNameNormalizer.normalize(name);
  }

  /// Extract a broadcast call sign (3-4 uppercase letters starting with W or K)
  /// from a channel name. Checks parenthesized call signs like (WABC) first,
  /// then tvgId patterns, then words in the name.
  static final _callSignInParens = RegExp(r'\(([WK][A-Z]{2,3})\)');
  static final _callSignInTvgId = RegExp(
    r'[.\-_]([wk][a-z]{2,3})(?:[.\-_]|$)',
    caseSensitive: false,
  );
  static final _callSignWord = RegExp(r'\b([WK][A-Z]{2,3})\b');

  static String? _extractCallSign(String name, String? tvgId) {
    // 1. Check parenthesized call sign: (WABC)
    final parenMatch = _callSignInParens.firstMatch(name);
    if (parenMatch != null) return parenMatch.group(1)!.toUpperCase();
    // 2. Check tvgId for embedded call sign: abcwabc.us, ABC.(WABC).New.York
    if (tvgId != null && tvgId.isNotEmpty) {
      final tvgMatch = _callSignInTvgId.firstMatch(tvgId);
      if (tvgMatch != null) return tvgMatch.group(1)!.toUpperCase();
      // Also try last segment before .us: e.g. "cbs2wcbs.us" → extract WCBS
      final dotParts = tvgId
          .replaceAll(RegExp(r'\.us$', caseSensitive: false), '')
          .split('.');
      for (final part in dotParts) {
        final m = RegExp(
          r'([wk][a-z]{2,3})$',
          caseSensitive: false,
        ).firstMatch(part);
        if (m != null) return m.group(1)!.toUpperCase();
      }
    }
    // 3. Check name for standalone call sign word
    final wordMatch = _callSignWord.firstMatch(
      name.replaceAll(RegExp(r'\(.*?\)'), ''),
    );
    if (wordMatch != null) return wordMatch.group(1)!.toUpperCase();
    return null;
  }

  /// Clear the search bar and re-apply filters.
  void _clearSearch() {
    if (_searchQuery.isEmpty) return;
    // Save non-empty query to history before clearing
    _addSearchHistory(_searchQuery);
    _searchQuery = '';
    _searchController.clear();
    _applyFilters();
  }

  /// Add a query to search history (persisted via SharedPreferences).
  void _addSearchHistory(String query) {
    final trimmed = query.trim();
    if (trimmed.isEmpty) return;
    _searchHistory.remove(trimmed);
    _searchHistory.insert(0, trimmed);
    if (_searchHistory.length > _kMaxSearchHistory) {
      _searchHistory = _searchHistory.sublist(0, _kMaxSearchHistory);
    }
    SharedPreferences.getInstance().then((prefs) {
      prefs.setStringList(_kSearchHistory, _searchHistory);
    });
  }

  List<String> _mobileRecentIds = const [];

  Future<void> _loadSearchHistory() async {
    final prefs = await SharedPreferences.getInstance();
    if (!mounted) return;
    setState(() {
      _searchHistory = prefs.getStringList(_kSearchHistory) ?? [];
      _mobileRecentIds = prefs.getStringList('mobile_recent_channel_ids') ?? [];
    });
  }

  /// Add default EPG sources on first run and kick off a background refresh.
  Future<void> _ensureEpgSources() async {
    final epgService = ref.read(epgRefreshServiceProvider);
    // The bundled demo registers its guide during catalog initialization.
    // Include it in the first refresh rather than waiting for the timer.
    await ref.read(providerManagerProvider).regionalCatalog.initialize();
    if (!mounted || epgService.stopping) return;
    await epgService.addDefaultSources();
    if (!mounted || epgService.stopping) return;
    // Refresh in background — don't block the UI
    epgService
        .refreshAllSources()
        .then((_) async {
          debugPrint('[EPG] Background refresh complete');
          if (!mounted || epgService.stopping) return;
          await _loadEpgData(
            ref.read(databaseProvider),
            _allChannels,
            _favoritedChannelIds,
          );
          if (mounted) setState(() {});
        })
        .catchError((e) {
          debugPrint('[EPG] Background refresh failed: $e');
        });
  }

  void _regionalCatalogChanged() {
    if (!mounted) return;
    final service = ref.read(providerManagerProvider).regionalCatalog;
    final player = ref.read(playerServiceProvider);
    if (!service.canUseCatalog &&
        player.currentChannelId?.startsWith('bobtv-channel-catalog:') == true) {
      unawaited(player.stop());
    }
    if (!service.busy) unawaited(_loadChannels());
  }

  @override
  void dispose() {
    // Riverpod invalidates ref before State.dispose. Detach the exact
    // instance subscribed in initState, even if the provider changed.
    _nowPlayingTimer?.cancel();
    _catalogListenable?.removeListener(_regionalCatalogChanged);
    unawaited(_epgRouteSubscription?.cancel());
    _routeRecovery.dispose();
    _epgUiRefresh?.dispose();
    _programmeArrivals?.dispose();
    _inlineProgrammePreview.removeListener(_onInlineProgrammeChanged);
    _inlineProgrammePreview.dispose();
    _searchController.dispose();
    _searchFocusNode.dispose();
    _sidebarSearchController.dispose();
    _sidebarFocusNode.dispose();
    _sidebarAllItemFocusNode.dispose();
    _firstChannelFocusNode.dispose();
    _channelListController.dispose();
    _guideScrollController.dispose();
    _guideVerticalController.dispose();
    _guideIdleTimer?.cancel();
    _searchDebounce?.cancel();
    _overlayTimer?.cancel();
    _volumeOverlayTimer?.cancel();
    _volumeSubscription?.cancel();
    _playingSubscription?.cancel();
    _activePlayerSubscription?.cancel();
    _providersSub?.cancel();
    _channelsSub?.cancel();
    _favoriteListsSub?.cancel();
    _favoriteMembersSub?.cancel();
    _favoritesReloadTimer?.cancel();
    _catalogReloadTimer?.cancel();
    _longPressTimer?.cancel();
    _focusNode.dispose();
    super.dispose();
  }

  Future<void> _loadChannels() async {
    if (_channelLoadInProgress) {
      _channelReloadQueued = true;
      return;
    }
    _channelLoadInProgress = true;
    _categoryCache.invalidate();
    _countryCache.invalidate();
    try {
      final database = ref.read(databaseProvider);
      await ref.read(providerManagerProvider).regionalCatalog.initialize();
      final isFirstLoad = !_initialLoadDone;

      // ── Micro-phase 1: providers + favIds (tiny queries) ──
      if (mounted) setState(() => _loadStatus = '正在载入电视源…');
      final results = await Future.wait([
        database.getAllProviders(),
        database.getAllFavoriteLists(),
        database.getAllFavoritedChannelIds(reconcile: false),
        SharedPreferences.getInstance(),
        database.getStructuredCategoryGroups(),
        database.getUserSourceCategoryGroups(),
      ]);
      final providers = results[0] as List<db.Provider>;
      _userSourceIds = providers
          .where((p) => !sharedInventoryProviderIds.contains(p.id))
          .map((p) => p.id)
          .toSet();
      final favLists = results[1] as List<db.FavoriteList>;
      final favChannelIds = results[2] as Set<String>;
      final prefs = results[3] as SharedPreferences;
      final categoryGroups = <String>{
        ...results[4] as List<String>,
        ...results[5] as List<String>,
        ..._pendingManualCategories.values.map((d) => d.group),
      }.toList();
      final navigationGroups = ChannelCategoryDestination.navigationCategories(
        categoryGroups
            .map(ChannelCategoryDestination.fromGroup)
            .whereType<ChannelCategoryDestination>(),
      );
      if (UserSourcePolicy.enabled) {
        navigationGroups.clear();
        navigationGroups.addAll(
          categoryGroups
              .map(
                (g) => ChannelCategoryDestination.fromGroup(g)?.category ?? g,
              )
              .toSet(),
        );
      }
      navigationGroups.addAll(
        categoryGroups.where(
          (g) =>
              ChannelCategoryDestination.fromGroup(g) == null &&
              !navigationGroups.contains(g),
        ),
      );
      _sharedCatalogAvailable =
          ref.read(providerManagerProvider).regionalCatalog.canUseCatalog &&
          !UserSourcePolicy.enabled &&
          providers.any(
            (provider) =>
                provider.id == WebsiteChannelCatalogService.providerId,
          );
      _pinnedInternationalCountries =
          (prefs.getStringList(_pinnedCountriesPreferenceKey) ??
                  const <String>[])
              .where((country) => country.trim().isNotEmpty)
              .map(ChannelCategoryClassifier.normalizeCountryName)
              .toSet()
              .toList();
      if (isFirstLoad) {
        _selectedInternationalCountry =
            ChannelCategoryClassifier.normalizeCountryName(
              prefs.getString(_lastCountryPreferenceKey) ?? '',
            );
      }
      _hideIpv6Sources =
          prefs.getBool(SourceVisibility.hideIpv6PreferenceKey) ?? false;

      // Vanity names (sync parse from already-loaded prefs)
      final vanityJson = prefs.getString('channel_vanity_names');
      if (vanityJson != null) {
        try {
          final decoded = jsonDecode(vanityJson) as Map<String, dynamic>;
          _vanityNames = decoded.map((k, v) => MapEntry(k, v as String));
        } catch (_) {}
      }

      var selectedGroup = _selectedGroup;
      if (isFirstLoad) {
        final savedGroup = prefs.getString(_kLastGroup);
        if (savedGroup == 'Favorites' ||
            (savedGroup?.startsWith('fav:') ?? false) ||
            navigationGroups.contains(savedGroup)) {
          selectedGroup = savedGroup!;
        } else {
          selectedGroup = ChannelCategoryDestination.initialCategory(
            categoryGroups,
          );
        }
      }

      if (navigationGroups.isNotEmpty &&
          selectedGroup != 'Favorites' &&
          !selectedGroup.startsWith('fav:') &&
          !navigationGroups.contains(selectedGroup))
        selectedGroup = navigationGroups.first;
      if (!mounted) return;
      setState(() {
        _providers = providers;
        _favoriteLists = favLists;
        _favoritedChannelIds = favChannelIds;
        _structuredCategoryGroups = categoryGroups;
        _groups = navigationGroups;
        _selectedGroup = selectedGroup;
      });

      await _loadGroupChannels(selectedGroup, preserveScroll: !isFirstLoad);
      if (!mounted) return;
      if (isFirstLoad) {
        setState(() => _initialLoadDone = true);
        // Historical membership expansion scans identity context. Existing
        // favorites can paint immediately; reconcile once after the first frame.
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (!mounted) return;
          unawaited(
            database.reconcileFavoriteMemberships().catchError(
              (Object error, StackTrace stack) => AppDiagnostics.instance
                  .recordError('favorite_background_reconcile', error, stack),
            ),
          );
        });
        if (!_startupHealthScheduled) {
          _startupHealthScheduled = true;
          Future.delayed(const Duration(seconds: 30), () {
            unawaited(DesktopUpdateService.instance.markStartupHealthy());
          });
        }
        await _restoreSession();
      }

      // Manual failover groups are small and can finish after the first frame.
      final foGroups = await database.getAllFailoverGroups();
      final foGroupMembers = <int, List<String>>{};
      for (final g in foGroups) {
        final members = await database.getFailoverGroupMembers(g.id);
        foGroupMembers[g.id] = members.map((m) => m.channelId).toList();
      }
      final foGroupIndex = await database.getFailoverGroupIndex();

      if (!mounted) return;
      setState(() {
        _failoverGroups = foGroups;
        _failoverGroupMembers = foGroupMembers;
        _failoverGroupIndex = foGroupIndex;
        _applyFilters(); // Re-filter to hide grouped channels
      });

      // Load EPG only for the active content category.
      setState(() => _epgLoading = true);
      await _loadEpgData(database, _allChannels, favChannelIds);
      if (mounted) setState(() => _epgLoading = false);
    } finally {
      _channelLoadInProgress = false;
      if (_channelReloadQueued && mounted) {
        _channelReloadQueued = false;
        unawaited(_loadChannels());
      }
    }
  }

  Future<void> _loadGroupChannels(
    String group, {
    bool preserveScroll = false,
  }) async {
    final generation = ++_categoryLoadGeneration;
    ref.read(streamAlternativesProvider).cancelPendingRebuild();
    final clock = Stopwatch()..start();
    try {
      final database = ref.read(databaseProvider);
      final scrollAnchor = preserveScroll ? _captureScrollAnchor() : null;
      if (mounted) {
        setState(() {
          _loadStatus = '正在载入 {0}…';
          _loadStatusArgs = [group];
          _categoryLoading = true;
          _categoryLoadError = null;
          _routeAvailabilityLoading = true;
          _verifiedRouteCounts = {};
          _verifiedRouteUrls = {};
          if (!preserveScroll) {
            _allChannels = [];
            _filteredChannels = [];
          }
        });
      }

      _manualCategories = {
        ...await ManualChannelCategory.load(),
        ..._pendingManualCategories,
      };
      if (!mounted || generation != _categoryLoadGeneration) return;
      final publicOnly =
          _simpleMode &&
          _sharedCatalogAvailable &&
          _userSourceIds.isEmpty &&
          group != 'Favorites' &&
          !group.startsWith('fav:');
      if (group == '国际') {
        final counts = Map<String, int>.of(
          await _countryCache.load(
            '$publicOnly',
            () =>
                database.getInternationalCountryCounts(publicOnly: publicOnly),
          ),
        );
        if (!mounted || generation != _categoryLoadGeneration) return;
        for (final destination in _manualCategories.values) {
          if (destination.category == '国际')
            counts.putIfAbsent(destination.country, () => 1);
        }
        _rebuildInternationalCountries(counts, group);
      }
      final country = group == '国际' ? _selectedInternationalCountry : null;
      final cacheKey = jsonEncode([
        group,
        country,
        publicOnly,
        _manualCategories.map(
          (url, destination) => MapEntry(url, destination.group),
        ),
        if (group == 'Favorites') _favoritedChannelIds.toList()..sort(),
      ]);
      final cached = _categoryCache.contains(cacheKey);
      final snapshot = await _categoryCache.load(cacheKey, () async {
        List<db.Channel> loaded;
        if (group == 'Favorites') {
          loaded = _favoritedChannelIds.isEmpty
              ? const []
              : await database.getChannelsByIds(_favoritedChannelIds);
        } else if (group.startsWith('fav:')) {
          loaded = await database.getChannelsInList(
            group.substring(4),
            reconcile: false,
          );
        } else {
          final candidates = await database.getChannelCategoryCandidates(
            group,
            internationalCountry: country,
            publicOnly: publicOnly,
          );
          final manual = await database.getChannelsByStreamUrls(
            _manualCategories.entries
                .where(
                  (entry) =>
                      entry.value.category == group &&
                      (country == null || entry.value.country == country),
                )
                .map((entry) => entry.key),
          );
          loaded =
              {
                    for (final channel in candidates) channel.id: channel,
                    for (final channel in manual) channel.id: channel,
                  }.values
                  .where(
                    (channel) =>
                        _categoryFor(channel) == group &&
                        (country == null || _countryFor(channel) == country),
                  )
                  .toList();
        }

        if (!ref.read(providerManagerProvider).regionalCatalog.canUseCatalog) {
          loaded = loaded
              .where(
                (c) => c.providerId != WebsiteChannelCatalogService.providerId,
              )
              .toList();
        }
        loaded = loaded
            .where(
              (c) =>
                  c.providerId == WebsiteChannelCatalogService.providerId ||
                  _userSourceIds.contains(c.providerId),
            )
            .toList();
        if (_simpleMode) {
          final personalCollection =
              group == 'Favorites' || group.startsWith('fav:');
          loaded = loaded
              .where(
                (channel) =>
                    _userSourceIds.contains(channel.providerId) ||
                    WebsiteChannelCatalogService.showInSimpleMode(
                      sharedCatalogAvailable: _sharedCatalogAvailable,
                      personalCollection: personalCollection,
                      providerId: channel.providerId,
                    ),
              )
              .toList();
        }

        final metadata = await Future.wait([
          database.channelPresentationKeys(loaded),
          database.channelMergeIds(loaded.map((c) => c.streamUrl)),
          database.publicCatalogChannelIds(loaded.map((c) => c.id)),
        ]);
        final categoryGroups = await database.publicCatalogCategoryGroups(
          loaded.map((c) => c.id),
        );
        return (
          channels: loaded,
          groups: categoryGroups,
          metadata: ChannelIndexMetadata(
            presentationKeys: metadata[0],
            mergeIds: metadata[1],
            catalogIds: metadata[2],
          ),
        );
      });
      if (!mounted || generation != _categoryLoadGeneration) return;
      final loaded = snapshot.channels;
      final unchanged = _sameChannelSnapshot(_allChannels, loaded);
      final firstCategory = !_initialCategoryReady;
      setState(() {
        _presentationKeys = snapshot.metadata.presentationKeys;
        _catalogCategoryGroups = snapshot.groups;
        _channelMergeIds = snapshot.metadata.mergeIds;
        if (!unchanged) {
          _allChannels = loaded;
        }
        _rebuildAutomaticChannelIndex();
        _applyFilters();
        _loadStatus = '{0}：载入 {1} 条线路，合并为 {2} 个频道';
        _loadStatusArgs = [group, loaded.length, _filteredChannels.length];
        _categoryLoading = false;
        _initialCategoryReady = true;
      });
      if (firstCategory) {
        WidgetsBinding.instance.addPostFrameCallback((_) {
          if (!mounted) return;
          AppDiagnostics.instance.log('channel_browser_first_frame', {
            'elapsedMs': clock.elapsedMilliseconds,
          });
        });
      }
      AppDiagnostics.instance.log('channel_category_loaded', {
        'elapsedMs': clock.elapsedMilliseconds,
        'rows': loaded.length,
        'cached': cached,
        'publicOnly': publicOnly,
      });
      if (!unchanged && scrollAnchor != null) {
        _restoreScrollAnchor(scrollAnchor);
      }
      unawaited(_refreshRouteAvailability(loaded, generation));
      // Let the ready category paint before preparing the playback index.
      await WidgetsBinding.instance.endOfFrame;
      if (!mounted || generation != _categoryLoadGeneration) return;
      final indexClock = Stopwatch()..start();
      AppDiagnostics.instance.log('channel_alternatives_build_started', {
        'rows': loaded.length,
      });
      await ref
          .read(streamAlternativesProvider)
          .rebuildForChannels(loaded, metadata: snapshot.metadata);
      AppDiagnostics.instance.log('channel_alternatives_build_completed', {
        'rows': loaded.length,
        'elapsedMs': indexClock.elapsedMilliseconds,
      });
      if (!mounted || generation != _categoryLoadGeneration) return;
      _playFirstFilteredChannelForGroup(group);
    } catch (error, stack) {
      AppDiagnostics.instance.recordError(
        'channel_category_load',
        error,
        stack,
      );
      if (mounted && generation == _categoryLoadGeneration) {
        setState(() {
          _categoryLoading = false;
          _routeAvailabilityLoading = false;
          _categoryLoadError = error;
          _loadStatus = '分类读取失败，可点击重试';
        });
      }
    }
  }

  String _countryFor(db.Channel channel) {
    final manual = _manualCategories[channel.streamUrl];
    if (manual != null) return manual.country;
    final explicit = ChannelCategoryDestination.fromGroup(channel.groupTitle);
    if (explicit != null) return explicit.country;
    if (channel.providerId == WebsiteChannelCatalogService.providerId) {
      return WebsiteChannelCatalogService.countryForGroup(channel.groupTitle);
    }
    final deterministic = ChannelCategoryClassifier.internationalCountryFor(
      name: channel.name,
      groupTitle: channel.groupTitle,
      tvgId: channel.tvgId,
    );
    if (deterministic != '未识别地区') return deterministic;
    return deterministic;
  }

  String _categoryFor(db.Channel channel) {
    final manual = _manualCategories[channel.streamUrl];
    if (manual != null) return manual.category;
    final explicit = ChannelCategoryDestination.fromGroup(channel.groupTitle);
    if (explicit != null) return explicit.category;
    if (channel.providerId == WebsiteChannelCatalogService.providerId) {
      return WebsiteChannelCatalogService.categoryForGroup(channel.groupTitle);
    }
    if (((UserSourcePolicy.enabled && _userSourceIds.contains(channel.providerId)) ||
            channel.id.startsWith('user:') ||
            channel.providerId == 'user-manual-routes') &&
        (channel.groupTitle?.isNotEmpty ?? false)) {
      return channel.groupTitle!;
    }
    return ChannelCategoryClassifier.classify(
      name: channel.name,
      groupTitle: channel.groupTitle,
      tvgId: channel.tvgId,
      streamUrl: channel.streamUrl,
    );
  }

  void _rebuildInternationalCountries(
    Map<String, int> internationalCountries,
    String group,
  ) {
    if (group != '国际') {
      _internationalCountries = [];
      return;
    }
    _internationalCountryCounts = internationalCountries;
    final sortedCountries = internationalCountries.keys.toList()
      ..sort((a, b) {
        if (a == '未识别地区') return 1;
        if (b == '未识别地区') return -1;
        const priority = ['香港', '澳门', '台湾'];
        final aPriority = priority.indexOf(a);
        final bPriority = priority.indexOf(b);
        if (aPriority >= 0 || bPriority >= 0) {
          if (aPriority < 0) return 1;
          if (bPriority < 0) return -1;
          return aPriority.compareTo(bPriority);
        }
        final countOrder = internationalCountries[b]!.compareTo(
          internationalCountries[a]!,
        );
        return countOrder != 0 ? countOrder : a.compareTo(b);
      });
    _internationalCountries = sortedCountries;
    if (!_internationalCountries.contains(_selectedInternationalCountry)) {
      _selectedInternationalCountry = _internationalCountries.firstOrNull ?? '';
      _selectedInternationalGenre = '全部';
    }
  }

  /// Loads EPG sources, mappings, and now-playing data in the background.
  /// Updates state incrementally so the UI is never blocked.
  Future<void> _loadEpgData(
    db.AppDatabase database,
    List<db.Channel> allChannels,
    Set<String> favChannelIds,
  ) async {
    final generation = ++_epgDataLoadGeneration;
    ++_nowPlayingLoadGeneration;
    final epgSources = (await database.getAllEpgSources())
        .where((s) => s.enabled)
        .toList();
    epgSources.sort((a, b) {
      int priority(String id) {
        if (id == 'hotel-cn-epg') return 0;
        if (id == 'hotel-cn-epg-extended') return 1;
        return 2;
      }

      return priority(a.id).compareTo(priority(b.id));
    });
    final currentSourceIds = epgSources.map((s) => s.id).toSet();
    final validIds = <String>{};
    final rawToPrefixed = <String, String>{};
    final epgNameToId = <String, String>{};
    final epgSportsServiceById = <String, String>{};
    final epgCallSignToId = <String, String>{}; // WABC → prefixed id
    final needsPrivateMatching = allChannels.any(
      (c) => c.providerId != WebsiteChannelCatalogService.providerId,
    );
    for (final src in epgSources) {
      final chs = await database.getEpgChannelsForSource(src.id);
      for (final ch in chs) {
        validIds.add(ch.id);
        if (src.id == serverEpgSourceId) {
          continue;
        }
        if (PlaylistEpgSources.contains(src.id)) {
          final sportsService =
              ChannelNameNormalizer.cctvSportsServiceKey(ch.displayName) ??
              ChannelNameNormalizer.cctvSportsServiceKey(ch.channelId);
          if (sportsService != null) epgSportsServiceById[ch.id] = sportsService;
          continue;
        }
        if (!needsPrivateMatching) continue;
        rawToPrefixed.putIfAbsent(ch.channelId.toLowerCase(), () => ch.id);
        final normName = _normalizeForEpgMatch(ch.displayName);
        if (normName.isNotEmpty) {
          epgNameToId.putIfAbsent(normName, () => ch.id);
        }
        final sportsService =
            ChannelNameNormalizer.cctvSportsServiceKey(ch.displayName) ??
            ChannelNameNormalizer.cctvSportsServiceKey(ch.channelId);
        if (sportsService != null) {
          epgSportsServiceById[ch.id] = sportsService;
        }
        // Index by call sign extracted from channelId (e.g. WABC.us → WABC)
        final rawUpper = ch.channelId.toUpperCase();
        final csMatch = RegExp(r'^([WK][A-Z]{2,3})\.').firstMatch(rawUpper);
        if (csMatch != null) {
          epgCallSignToId.putIfAbsent(csMatch.group(1)!, () => ch.id);
        }
        // Also index from local station IDs like abc.ny.newyork.wabc
        final dotParts = ch.channelId.split('.');
        if (dotParts.length >= 4) {
          final lastPart = dotParts.last.toUpperCase();
          if (RegExp(r'^[WK][A-Z]{2,3}$').hasMatch(lastPart)) {
            epgCallSignToId.putIfAbsent(lastPart, () => ch.id);
          }
        }
      }
    }

    final mappings = await database.getMappingsForChannelIds({
      ...allChannels.map((channel) => channel.id),
      ...favChannelIds,
    });
    final epgMap = <String, String>{};
    for (final m in mappings) {
      final directKey = (m.epgChannelId.startsWith('${m.epgSourceId}_')
          ? m.epgChannelId
          : '${m.epgSourceId}_${m.epgChannelId}');
      if (m.locked || m.source == 'manual' || m.source == 'server' ||
          PlaylistEpgSources.contains(m.epgSourceId)) {
        epgMap[m.channelId] =
            currentSourceIds.contains(m.epgSourceId) &&
                validIds.contains(directKey)
            ? directKey
            : '';
        continue;
      }
      if (currentSourceIds.contains(m.epgSourceId)) {
        epgMap[m.channelId] = directKey;
      } else {
        for (final srcId in currentSourceIds) {
          if (PlaylistEpgSources.contains(srcId)) continue;
          final candidate = '${srcId}_${m.epgChannelId}';
          if (validIds.contains(candidate)) {
            epgMap[m.channelId] = candidate;
            break;
          }
        }
      }
    }

    // Build failover name index + EPG scope
    final normNameIndex = <String, List<String>>{};
    for (final c in allChannels) {
      final norm = _automaticChannelKey(c);
      (normNameIndex[norm] ??= []).add(c.id);
    }
    final epgScopeIds = <String>{...favChannelIds};
    final favChannels = allChannels.where((c) => favChannelIds.contains(c.id));
    for (final fav in favChannels) {
      final normName = _automaticChannelKey(fav);
      final alts = normNameIndex[normName];
      if (alts != null) epgScopeIds.addAll(alts);
    }

    // Collect EPG channel IDs for now-playing lookup
    final epgChannelIds = <String>{};
    bool acceptsEpg(db.Channel channel, String epgId) {
      if (channel.providerId == WebsiteChannelCatalogService.providerId)
        return true;
      final channelService =
          ChannelNameNormalizer.cctvSportsServiceKey(channel.name) ??
          ChannelNameNormalizer.cctvSportsServiceKey(channel.tvgName ?? '') ??
          ChannelNameNormalizer.cctvSportsServiceKey(channel.tvgId ?? '');
      if (channelService == null) return true;
      final epgService =
          epgSportsServiceById[epgId] ??
          ChannelNameNormalizer.cctvSportsServiceKey(epgId);
      return channelService == epgService;
    }

    for (final c in allChannels) {
      if (!epgScopeIds.contains(c.id)) continue;
      final mapped = epgMap[c.id];
      if (mapped == '') continue;
      if (mapped != null && mapped.isNotEmpty && acceptsEpg(c, mapped)) {
        epgChannelIds.add(mapped);
        continue;
      }
      if (c.providerId == WebsiteChannelCatalogService.providerId) continue;
      if (c.tvgId != null && c.tvgId!.isNotEmpty) {
        final prefixed = rawToPrefixed[c.tvgId!.toLowerCase()];
        if (prefixed != null && acceptsEpg(c, prefixed)) {
          epgChannelIds.add(prefixed);
          continue;
        }
      }
      // Fallback: match by normalized channel name
      final normName = _normalizeForEpgMatch(c.name);
      if (normName.isNotEmpty) {
        final byName = epgNameToId[normName];
        if (byName != null && acceptsEpg(c, byName)) {
          epgChannelIds.add(byName);
          continue;
        }
      }
      // Fallback: match by call sign (WABC, WCBS, WNYW)
      final callSign = _extractCallSign(c.name, c.tvgId);
      if (callSign != null) {
        final byCs = epgCallSignToId[callSign];
        if (byCs != null) epgChannelIds.add(byCs);
      }
    }
    List<db.EpgProgramme> nowPlaying = [];
    if (epgChannelIds.isNotEmpty) {
      nowPlaying = await database.getNowPlaying(epgChannelIds.toList());
    }

    final programmeEnds = {
      ...await database.getEpgProgrammeCoverageEnds(),
      ...await database.getServerGuideEnds(),
    };
    if (!mounted || generation != _epgDataLoadGeneration) return;
    setState(() {
      _nowPlaying = nowPlaying;
      _epgMappings = epgMap;
      _validEpgChannelIds = validIds;
      _epgProgrammeEnds = programmeEnds;
      _rawToPrefixedEpg = rawToPrefixed;
      _epgNameToId = epgNameToId;
      _epgSportsServiceById = epgSportsServiceById;
      _epgCallSignToId = epgCallSignToId;
    });
    _refreshInlineProgrammeStrip();
  }

  Future<void> _restoreSession() async {
    final prefs = await SharedPreferences.getInstance();
    _use24HourTime = prefs.getBool(_kUse24HourTime) ?? false;

    // Restore EPG timeshifts
    final tsJson = prefs.getString(_kEpgTimeshifts);
    if (tsJson != null) {
      try {
        final decoded = jsonDecode(tsJson) as Map<String, dynamic>;
        _epgTimeshifts.clear();
        decoded.forEach((k, v) => _epgTimeshifts[k] = v as int);
      } catch (_) {}
    }
    final lastChannelId = prefs.getString(_kLastChannelId);

    if (lastChannelId != null && _filteredChannels.isNotEmpty) {
      final idx = _filteredChannels.indexWhere((c) => c.id == lastChannelId);
      if (idx >= 0) {
        _selectChannel(idx);
      }
    }

    // Refresh EPG now-playing after restoring timeshifts and group
    _refreshNowPlaying();
  }

  Future<void> _saveSession() async {
    final prefs = await SharedPreferences.getInstance();
    if (prefs.getString(_kLastGroup) != _selectedGroup) {
      await prefs.setString(_kLastGroup, _selectedGroup);
    }
    final channelId = _selectedIndex >= 0 ? _previewChannel?.id : null;
    if (channelId != null && prefs.getString(_kLastChannelId) != channelId) {
      await prefs.setString(_kLastChannelId, channelId);
    }
  }

  void _applyFilters() {
    var channels = _allChannels;

    // When sidebar search is active, search ALL channels regardless of group
    if (_sidebarSearchQuery.isNotEmpty) {
      final terms = _sidebarSearchQuery
          .split(RegExp(r'\s+'))
          .where((t) => t.isNotEmpty)
          .toList();
      channels = channels.where((c) {
        final nowPlaying = _getChannelNowPlaying(c) ?? '';
        final haystack = '${c.name} ${c.groupTitle ?? ''} $nowPlaying'
            .toLowerCase();
        return terms.every((t) => haystack.contains(t));
      }).toList();
    } else {
      // Group filters only apply when not searching
      if (_selectedGroup == 'Favorites') {
        channels = channels
            .where((c) => _favoritedChannelIds.contains(c.id))
            .toList();
      } else if (_selectedGroup.startsWith('fav:')) {
        // _allChannels already contains this exact list. A second asynchronous
        // query here repeated on every route/EPG update and could overwrite a
        // newer category with a late favorite-list response.
      } else {
        channels = channels.where((c) {
          if (_selectedGroup == '国际') {
            return _countryFor(c) == _selectedInternationalCountry &&
                _internationalMediaOf(c) == _selectedInternationalMedia &&
                (_selectedInternationalGenre == '全部' ||
                    _matchesInternationalGenre(c, _selectedInternationalGenre));
          }
          return _categoryFor(c) == _selectedGroup;
        }).toList();
      }
    }

    // Search the currently loaded category. Other categories remain lazy.
    if (_searchQuery.isNotEmpty) {
      final tokens = _searchQuery
          .toLowerCase()
          .split(RegExp(r'\s+'))
          .where((t) => t.isNotEmpty)
          .toList();
      if (tokens.isNotEmpty) {
        channels = _allChannels.where((c) {
          final haystack =
              '${c.name}\x00${_vanityNames[c.id] ?? ''}\x00${c.groupTitle ?? ''}\x00${c.tvgId ?? ''}'
                  .toLowerCase();
          return tokens.every((t) => haystack.contains(t));
        }).toList();
      }
    }

    if (_hideIpv6Sources) {
      channels = channels.where((channel) => !_isIpv6Channel(channel)).toList();
    }

    if ((_simpleMode || !_showUnavailableSources) &&
        _selectedGroup != 'Favorites' &&
        !_selectedGroup.startsWith('fav:')) {
      channels = channels.where((channel) {
        // A reviewed public route with no measurement in this network must
        // remain selectable. Global retirement removes it from the database.
        if (channel.providerId == WebsiteChannelCatalogService.providerId ||
            _userSourceIds.contains(channel.providerId)) {
          return true;
        }
        final key = _automaticChannelKey(channel);
        return (_verifiedRouteCounts[key.isEmpty ? channel.id : key] ?? 0) > 0;
      }).toList();
    }

    _filteredChannels = _deduplicateChannels(channels);
    if (_groups.contains(_selectedGroup)) {
      _filteredChannels.sort(
        (a, b) => (a.channelNumber ?? a.sortOrder).compareTo(
          b.channelNumber ?? b.sortOrder,
        ),
      );
    }
    if (_selectedIndex >= 0) {
      _selectedIndex = ChannelListIdentity.indexOf(
        _filteredChannels,
        _previewChannel?.id,
        (channel) => channel.id,
      );
    }
  }

  List<db.Channel> _deduplicateChannels(List<db.Channel> channels) {
    return ChannelPresentationIdentity.representatives(
      channels.where(
        (c) =>
            !(_hideIpv6Sources && _isIpv6Channel(c)) &&
            !_hasInvalidStreamMetadata(c),
      ),
      idOf: (c) => c.id,
      keyOf: (c) => _automaticChannelKey(c),
      scoreOf: _representativeScore,
      playingId: _previewChannel?.id,
    );
  }

  bool _sameChannelSnapshot(List<db.Channel> previous, List<db.Channel> next) {
    if (previous.length != next.length) return false;
    for (var index = 0; index < previous.length; index++) {
      final left = previous[index];
      final right = next[index];
      if (left.id != right.id ||
          left.name != right.name ||
          left.streamUrl != right.streamUrl ||
          left.groupTitle != right.groupTitle ||
          left.tvgLogo != right.tvgLogo) {
        return false;
      }
    }
    return true;
  }

  ({String channelId, double intraRowOffset, bool guide})?
  _captureScrollAnchor() {
    final guide = _showGuideView;
    final controller = guide
        ? _guideVerticalController
        : _channelListController;
    if (!controller.hasClients || _filteredChannels.isEmpty) return null;
    final rowHeight = guide ? 48.0 : 52.0;
    final rawIndex = (controller.offset / rowHeight).floor();
    final index = rawIndex.clamp(0, _filteredChannels.length - 1);
    return (
      channelId: _filteredChannels[index].id,
      intraRowOffset: controller.offset - index * rowHeight,
      guide: guide,
    );
  }

  void _restoreScrollAnchor(
    ({String channelId, double intraRowOffset, bool guide}) anchor,
  ) {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final index = _filteredChannels.indexWhere(
        (channel) => channel.id == anchor.channelId,
      );
      if (index < 0) return;
      final controller = anchor.guide
          ? _guideVerticalController
          : _channelListController;
      if (!controller.hasClients) return;
      final rowHeight = anchor.guide ? 48.0 : 52.0;
      final target = (index * rowHeight + anchor.intraRowOffset).clamp(
        0.0,
        controller.position.maxScrollExtent,
      );
      controller.jumpTo(target);
    });
  }

  String _automaticChannelKey(db.Channel channel) {
    final merged = _channelMergeIds[canonicalRouteUrl(channel.streamUrl)];
    if (merged != null) return 'manual:$merged';
    final presentation = _presentationKeys[channel.id];
    if (presentation != null) return presentation;
    if (channel.providerId == WebsiteChannelCatalogService.providerId) {
      return 'catalog:${channel.id}';
    }
    final cached = _automaticKeyByChannelId[channel.id];
    if (cached != null) return cached;
    final vanity = _vanityNames[channel.id];
    final key = ChannelNameNormalizer.normalize(
      vanity != null && vanity.isNotEmpty ? vanity : channel.name,
    );
    final qualityKey = _isUltraHdChannel(channel) ? 'uhd' : 'standard';
    final qualifiedKey = '$key|$qualityKey';
    _automaticKeyByChannelId[channel.id] = qualifiedKey;
    return qualifiedKey;
  }

  Iterable<String> _internationalGenresOf(db.Channel channel) =>
      (_catalogCategoryGroups[channel.id] ?? [channel.groupTitle ?? '']).map(
        ChannelCategoryClassifier.internationalGenreFor,
      );

  String _internationalMediaOf(db.Channel channel) =>
      ChannelCategoryClassifier.internationalMediaFor(
        name: channel.name,
        groupTitle: channel.groupTitle,
        streamUrl: channel.streamUrl,
      );

  void _selectInternationalMedia(String media) {
    if (_selectedInternationalMedia == media) return;
    setState(() {
      _selectedInternationalMedia = media;
      _selectedInternationalGenre = '全部';
      _selectedIndex = -1;
      _applyFilters();
    });
    unawaited(_refreshRouteAvailability(_allChannels, _categoryLoadGeneration));
  }

  bool _matchesInternationalGenre(db.Channel channel, String genre) =>
      _internationalGenresOf(channel).contains(genre);

  bool _isUltraHdChannel(db.Channel channel) {
    return ChannelNameNormalizer.isUltraHd(channel.name) ||
        ChannelNameNormalizer.isUltraHd(channel.tvgName ?? '') ||
        ChannelNameNormalizer.isUltraHd(channel.tvgId ?? '');
  }

  bool _hasCompatibleQuality(db.Channel first, db.Channel second) {
    if (_hideIpv6Sources && _isIpv6Channel(second)) return false;
    if (first.providerId == WebsiteChannelCatalogService.providerId &&
        second.providerId == WebsiteChannelCatalogService.providerId) {
      return _automaticChannelKey(first) == _automaticChannelKey(second);
    }
    if (_hasInvalidStreamMetadata(second)) return false;
    if (_isUltraHdChannel(first) != _isUltraHdChannel(second)) return false;
    final firstSportsService = _sportsServiceForChannel(first);
    final secondSportsService = _sportsServiceForChannel(second);
    return firstSportsService == null ||
        secondSportsService == null ||
        firstSportsService == secondSportsService;
  }

  String? _sportsServiceForChannel(db.Channel channel) {
    return ChannelNameNormalizer.cctvSportsServiceKeyFromStreamUrl(
          channel.streamUrl,
        ) ??
        ChannelNameNormalizer.cctvSportsServiceKey(channel.name) ??
        ChannelNameNormalizer.cctvSportsServiceKey(channel.tvgName ?? '') ??
        ChannelNameNormalizer.cctvSportsServiceKey(channel.tvgId ?? '');
  }

  bool _hasInvalidStreamMetadata(db.Channel channel) {
    if (channel.providerId == WebsiteChannelCatalogService.providerId)
      return false;
    final names = [channel.name, channel.tvgName ?? '', channel.tvgId ?? ''];
    return ChannelNameNormalizer.hasCctvSportsMetadataConflict(
          names: names,
          streamUrl: channel.streamUrl,
        ) ||
        ChannelNameNormalizer.hasUltraHdMetadataConflict(
          names: names,
          streamUrl: channel.streamUrl,
        );
  }

  bool _isIpv6Provider(db.Provider provider) {
    return SourceVisibility.isIpv6Provider(
      id: provider.id,
      name: provider.name,
      url: provider.url,
    );
  }

  bool _isIpv6Channel(db.Channel channel) {
    if (SourceVisibility.isIpv6StreamUrl(channel.streamUrl)) return true;
    for (final provider in _providers) {
      if (provider.id == channel.providerId) return _isIpv6Provider(provider);
    }
    return channel.providerId.toLowerCase().contains('ipv6');
  }

  Future<void> _setHideIpv6Sources(bool value) async {
    if (_hideIpv6Sources == value) return;
    final previewWasHidden =
        value && _previewChannel != null && _isIpv6Channel(_previewChannel!);
    setState(() {
      _hideIpv6Sources = value;
      if (previewWasHidden) {
        _previewChannel = null;
        _selectedIndex = -1;
        _previousChannelId = null;
        _pendingChannelId = null;
        _preparedChannelId = null;
      }
      _rebuildAutomaticChannelIndex();
      _applyFilters();
    });
    final playerService = ref.read(playerServiceProvider);
    if (previewWasHidden) {
      await playerService.stop();
    } else {
      await playerService.updateFailoverAlternatives(
        _previewChannel == null
            ? null
            : _automaticAlternativeUrls(_previewChannel!),
      );
    }

    final prefs = await SharedPreferences.getInstance();
    await prefs.setBool(SourceVisibility.hideIpv6PreferenceKey, value);
    await ref.read(streamAlternativesProvider).rebuildForChannels(_allChannels);
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          value
              ? AppMessages.text(context, "已隐藏 IPv6 源")
              : AppMessages.text(context, "已显示 IPv6 源"),
        ),
        duration: const Duration(seconds: 2),
        behavior: SnackBarBehavior.floating,
        width: 220,
      ),
    );
  }

  void _rebuildAutomaticChannelIndex() {
    _automaticKeyByChannelId.clear();
    _automaticUrlsByKey.clear();
    _automaticUrlSetsByKey.clear();
    for (final channel in _allChannels) {
      if (_hideIpv6Sources && _isIpv6Channel(channel)) continue;
      if (_hasInvalidStreamMetadata(channel)) continue;
      final key = _automaticChannelKey(channel);
      if (key.isEmpty || channel.streamUrl.isEmpty) continue;
      final urls = _automaticUrlSetsByKey.putIfAbsent(key, () => <String>{});
      final url = canonicalRouteUrl(channel.streamUrl);
      if (urls.add(url)) {
        _automaticUrlsByKey.putIfAbsent(key, () => <String>[]).add(url);
      }
    }
  }

  int _representativeScore(db.Channel channel) {
    var score = 0;
    if (_verifiedRouteUrls.contains(canonicalRouteUrl(channel.streamUrl)))
      score += 100;
    if (_epgMappings.containsKey(channel.id)) score += 8;
    if (channel.tvgId?.isNotEmpty ?? false) score += 4;
    if (channel.tvgLogo?.isNotEmpty ?? false) score += 2;
    if (_vanityNames.containsKey(channel.id)) score += 1;
    return score;
  }

  List<String> _automaticAlternativeUrls(
    db.Channel channel, {
    bool includeUnverified = false,
  }) {
    final key = _automaticChannelKey(channel);
    if (key.isEmpty) return const [];
    final urls = (_automaticUrlsByKey[key] ?? const <String>[])
        .where(
          (url) =>
              url != canonicalRouteUrl(channel.streamUrl) &&
              (includeUnverified ||
                  !_simpleMode ||
                  channel.providerId ==
                      WebsiteChannelCatalogService.providerId ||
                  _verifiedRouteUrls.contains(url)),
        )
        .toList();
    final tracker = ref.read(streamHealthTrackerProvider);
    final order = {for (var i = 0; i < urls.length; i++) urls[i]: i};
    urls.sort((a, b) {
      final verified =
          (_verifiedRouteUrls.contains(b) ? 1 : 0) -
          (_verifiedRouteUrls.contains(a) ? 1 : 0);
      if (verified != 0 &&
          channel.providerId != WebsiteChannelCatalogService.providerId)
        return verified;
      final health = tracker.getScore(b).compareTo(tracker.getScore(a));
      return health != 0 ? health : order[a]!.compareTo(order[b]!);
    });
    return urls;
  }

  int _candidateRouteCount(db.Channel channel) {
    final key = _automaticChannelKey(channel);
    final urls = _automaticUrlSetsByKey[key];
    if (urls == null || urls.isEmpty) return 1;
    return urls.length +
        (urls.contains(canonicalRouteUrl(channel.streamUrl)) ? 0 : 1);
  }

  int _verifiedRouteCount(db.Channel channel) {
    final key = _automaticChannelKey(channel);
    return _verifiedRouteCounts[key.isEmpty ? channel.id : key] ?? 0;
  }

  int _verifiedAlternativeCount(db.Channel channel) {
    final count = _verifiedRouteCount(channel);
    return count -
        (_verifiedRouteUrls.contains(canonicalRouteUrl(channel.streamUrl))
            ? 1
            : 0);
  }

  Future<void> _refreshRouteAvailability(
    List<db.Channel> channels,
    int generation,
  ) async {
    final revision = ++_availabilityRevision;
    // A country tab only reads that country's checks. Other countries remain
    // available for cross-category merge searches on explicit request.
    if (_selectedGroup == '国际') {
      channels = channels
          .where(
            (c) =>
                _countryFor(c) == _selectedInternationalCountry &&
                _internationalMediaOf(c) == _selectedInternationalMedia &&
                (_selectedInternationalGenre == '全部' ||
                    _matchesInternationalGenre(c, _selectedInternationalGenre)),
          )
          .toList();
    }
    ref
        .read(sourceMaintenanceCoordinatorProvider)
        .routeStates
        .queueCategory(channels.map((channel) => channel.streamUrl));
    List<db.StreamCheck> checks;
    try {
      checks = await ref
          .read(databaseProvider)
          .getStreamChecksForChannels(channels)
          .timeout(const Duration(seconds: 5));
    } catch (error, stack) {
      AppDiagnostics.instance.recordError(
        'channel_availability_read',
        error,
        stack,
      );
      if (mounted &&
          generation == _categoryLoadGeneration &&
          revision == _availabilityRevision) {
        setState(() {
          _routeAvailabilityLoading = false;
          _applyFilters();
        });
      }
      return;
    }
    if (!mounted ||
        generation != _categoryLoadGeneration ||
        revision != _availabilityRevision)
      return;
    final checkByRoute = <String, db.StreamCheck>{
      for (final check in checks)
        '${check.providerId}\u0000${check.streamUrl}': check,
    };
    final recent = DateTime.now().subtract(const Duration(days: 7));
    final validByChannel = <String, Set<String>>{};
    final verifiedUrls = <String>{};
    for (final channel in channels) {
      final check =
          checkByRoute['${channel.providerId}\u0000${channel.streamUrl}'];
      final lastVerifiedAt = check?.lastCheckedAt ?? check?.lastSuccessAt;
      if (check == null ||
          check.retired ||
          check.consecutiveFailures != 0 ||
          check.lastSuccessAt == null ||
          lastVerifiedAt == null ||
          lastVerifiedAt.isBefore(recent))
        continue;
      final key = _automaticChannelKey(channel);
      (validByChannel[key.isEmpty ? channel.id : key] ??= <String>{}).add(
        canonicalRouteUrl(channel.streamUrl),
      );
      verifiedUrls.add(canonicalRouteUrl(channel.streamUrl));
    }
    setState(() {
      _verifiedRouteCounts = validByChannel.map(
        (key, urls) => MapEntry(key, urls.length),
      );
      _verifiedRouteUrls = verifiedUrls;
      _routeAvailabilityLoading = false;
      _applyFilters();
    });
    _playFirstFilteredChannelForGroup(_selectedGroup);
  }

  Future<void> _selectGroupAndPlayFirst(String group) async {
    if (_selectedGroup == group) return;
    setState(() {
      _clearSearch();
      _selectedGroup = group;
      _compactChinaSection = null;
      _selectedIndex = -1;
      _pendingAutoplayGroup = group;
      _filteredChannels = [];
    });
    _saveSession();
    await _loadGroupChannels(group);
    if (!mounted || _selectedGroup != group) return;
    setState(() => _epgLoading = true);
    await _loadEpgData(
      ref.read(databaseProvider),
      _allChannels,
      _favoritedChannelIds,
    );
    if (mounted && _selectedGroup == group) {
      setState(() => _epgLoading = false);
    }
  }

  List<String> _internationalGenresForSelectedCountry() {
    if (_selectedGroup != '国际' || _selectedInternationalCountry.isEmpty) {
      return const [];
    }
    final found = <String>{};
    for (final channel in _allChannels) {
      if (_countryFor(channel) == _selectedInternationalCountry &&
          _internationalMediaOf(channel) == _selectedInternationalMedia) {
        found.addAll(_internationalGenresOf(channel));
      }
    }
    return [
      '全部',
      ...ChannelCategoryClassifier.internationalGenres.where(found.contains),
      ...(found
          .difference(ChannelCategoryClassifier.internationalGenres.toSet())
          .toList()
        ..sort()),
    ];
  }

  Future<void> _selectInternationalCountry(String country) async {
    if (_selectedInternationalCountry == country) return;
    setState(() {
      _selectedInternationalCountry = country;
      _selectedInternationalMedia = '电视';
      _selectedInternationalGenre = '全部';
      _selectedIndex = -1;
      _filteredChannels = [];
    });
    unawaited(_saveSelectedInternationalCountry(country));
    await _loadGroupChannels('国际');
    if (!mounted ||
        _selectedGroup != '国际' ||
        _selectedInternationalCountry != country)
      return;
    await _loadEpgData(
      ref.read(databaseProvider),
      _allChannels,
      _favoritedChannelIds,
    );
  }

  Future<void> _saveSelectedInternationalCountry(String country) async {
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString(_lastCountryPreferenceKey, country);
  }

  Future<void> _selectPinnedCountry(String country) async {
    if (_selectedGroup == '国际') {
      await _selectInternationalCountry(country);
      return;
    }
    _selectedInternationalCountry = country;
    _selectedInternationalGenre = '全部';
    unawaited(_saveSelectedInternationalCountry(country));
    await _selectGroupAndPlayFirst('国际');
  }

  Future<void> _togglePinnedCountry(String country) async {
    setState(() {
      if (_pinnedInternationalCountries.contains(country)) {
        _pinnedInternationalCountries.remove(country);
      } else {
        _pinnedInternationalCountries.add(country);
      }
    });
    final prefs = await SharedPreferences.getInstance();
    await prefs.setStringList(
      _pinnedCountriesPreferenceKey,
      _pinnedInternationalCountries,
    );
  }

  Future<void> _showCountryPinMenu(String country, Offset position) async {
    final pinned = _pinnedInternationalCountries.contains(country);
    final overlay = Overlay.of(context).context.findRenderObject() as RenderBox;
    final choice = await showMenu<bool>(
      context: context,
      color: BobTvPalette.raised,
      elevation: 20,
      shadowColor: Colors.black54,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(16),
        side: const BorderSide(color: BobTvPalette.outline),
      ),
      position: RelativeRect.fromLTRB(
        position.dx,
        position.dy,
        overlay.size.width - position.dx,
        overlay.size.height - position.dy,
      ),
      items: [
        PopupMenuItem<bool>(
          value: true,
          child: Row(
            children: [
              Icon(
                pinned ? Icons.push_pin_outlined : Icons.push_pin_rounded,
                size: 19,
                color: BobTvPalette.accent,
              ),
              const SizedBox(width: 12),
              Text(
                pinned
                    ? AppMessages.text(context, "取消钉选主导航分类")
                    : AppMessages.text(context, "钉选到主导航分类"),
                style: const TextStyle(color: Colors.white),
              ),
            ],
          ),
        ),
      ],
    );
    if (mounted && choice == true) await _togglePinnedCountry(country);
  }

  void _selectInternationalGenre(String genre) {
    if (_selectedInternationalGenre == genre) return;
    setState(() {
      _selectedInternationalGenre = genre;
      _selectedIndex = -1;
      _applyFilters();
    });
    unawaited(_refreshRouteAvailability(_allChannels, _categoryLoadGeneration));
  }

  void _playFirstFilteredChannelForGroup(String group) {
    if (!mounted || _selectedGroup != group) return;
    if (_pendingAutoplayGroup != group) return;
    if (_selectedIndex >= 0 || _filteredChannels.isEmpty) return;
    _pendingAutoplayGroup = null;
    _selectChannel(0);
  }

  Future<void> _selectChannelById(
    String channelId, {
    bool force = false,
  }) async {
    final index = ChannelListIdentity.indexOf(
      _filteredChannels,
      channelId,
      (channel) => channel.id,
    );
    if (index >= 0) await _selectChannel(index, force: force);
  }

  Future<void> _onSimpleChannelTap(db.Channel channel) =>
      _selectChannelById(channel.id);

  void _refreshInlineProgrammeStrip({bool forceRefresh = false}) {
    final index = ChannelListIdentity.indexOf(
      _filteredChannels,
      _inlineProgrammePreview.selectedChannelId,
      (c) => c.id,
    );
    if (index < 0) return;
    final channel = _filteredChannels[index];
    if (channel.streamUrl.isEmpty) return;
    unawaited(
      _inlineProgrammePreview.select(
        channelId: channel.id,
        epgChannelId: _getEpgId(channel),
        timeshiftHours: _epgTimeshifts[channel.id] ?? 0,
        forceRefresh: forceRefresh,
      ),
    );
  }

  void _onInlineProgrammeChanged() {
    if (!mounted) return;
    final id = _inlineProgrammePreview.selectedChannelId;
    final visible = id != null;
    final reveal = visible && _lastVisibleProgrammeChannel != id;
    _lastVisibleProgrammeChannel = visible ? id : null;
    setState(() {});
    if (!reveal || !_simpleMode) return;
    // Reveal the expanded row after its size animation, without moving on
    // periodic guide refreshes or applying a stale click to another channel.
    Future<void>.delayed(const Duration(milliseconds: 240), () {
      if (!mounted || _inlineProgrammePreview.selectedChannelId != id) return;
      final stripContext = _inlineProgrammeStripKey.currentContext;
      if (stripContext == null || !stripContext.mounted) return;
      unawaited(
        Scrollable.ensureVisible(
          stripContext,
          alignmentPolicy: ScrollPositionAlignmentPolicy.keepVisibleAtEnd,
          duration: const Duration(milliseconds: 180),
          curve: Curves.easeOutCubic,
        ),
      );
    });
  }

  Future<void> _selectChannel(
    int index, {
    bool force = false,
    String? preferredUrl,
    bool onlyRequestedRoute = false,
    bool direct = false,
  }) async {
    if (index < 0 || index >= _filteredChannels.length) return;
    _routeRecovery.cancel();
    final channel = _filteredChannels[index];
    if (channel.streamUrl.isEmpty) return;
    unawaited(
      _inlineProgrammePreview.select(
        channelId: channel.id,
        epgChannelId: _getEpgId(channel),
        timeshiftHours: _epgTimeshifts[channel.id] ?? 0,
      ),
    );
    final playerService = ref.read(playerServiceProvider);
    final isPlayingChannel =
        playerService.currentUrl != null &&
        (playerService.currentChannelId == channel.id ||
            (playerService.currentChannelId == null &&
                playerService.currentUrl == channel.streamUrl));
    // A rapid second click may arrive after the preview already became the
    // active player. It must not reopen that same stream as a forced selection.
    if (isPlayingChannel && preferredUrl == null) {
      unawaited(
        ref
            .read(sourceMaintenanceCoordinatorProvider)
            .routeStates
            .priority([
              channel.streamUrl,
              ..._automaticAlternativeUrls(channel, includeUnverified: true),
            ])
            .catchError((Object error, StackTrace stack) {
              AppDiagnostics.instance.recordError(
                'selected_channel_route_sync',
                error,
                stack,
              );
            }),
      );
      ++_channelSelectionGeneration;
      _pendingAutoplayGroup = null;
      final hadPreview =
          _pendingChannelId != null ||
          _preparedChannelId != null ||
          playerService.preparedChannelId != null;
      if (hadPreview || _selectedIndex != index) {
        setState(() {
          _pendingChannelId = null;
          _preparedChannelId = null;
          _selectedIndex = index;
          _previewChannel = channel;
        });
      }
      if (hadPreview) await playerService.discardPreparedChannel();
      return;
    }
    if (!force && preferredUrl == null && channel.id == _pendingChannelId)
      return;
    if (preferredUrl != null) _cardRouteSelection[channel.id] = preferredUrl;
    final selectionGeneration = ++_channelSelectionGeneration;
    _pendingAutoplayGroup = null;
    if (playerService.preparedChannelId != null &&
        playerService.preparedChannelId != channel.id) {
      unawaited(playerService.discardPreparedChannel());
    }

    final hasActivePlayback =
        playerService.currentUrl != null &&
        (playerService.player.state.playing ||
            playerService.player.state.buffering ||
            playerService.preparedChannelId == channel.id);
    // Both single and double clicks reuse a decoded preview. Force-play only
    // bypasses preparation when there is no prepared player to transfer.
    final commitPreview =
        !direct &&
        preferredUrl == null &&
        _simpleMode &&
        hasActivePlayback &&
        playerService.preparedChannelId == channel.id;
    final prepareOnly =
        !direct && !force && _simpleMode && hasActivePlayback && !commitPreview;
    if (hasActivePlayback) {
      setState(() {
        _pendingChannelId = channel.id;
        if (!commitPreview) _preparedChannelId = null;
      });
    }
    // The decoder is already open and verified. Transfer its ownership before
    // any cold-selection work or network synchronization; do not reopen it.
    if (commitPreview) {
      var committed = false;
      try {
        committed = await playerService.commitPreparedChannel(channel.id);
      } catch (error, stack) {
        AppDiagnostics.instance.recordError(
          'channel_preview_commit',
          error,
          stack,
        );
      }
      if (!mounted || selectionGeneration != _channelSelectionGeneration)
        return;
      if (committed) {
        _finishChannelSelection(channel);
      } else {
        setState(() {
          _pendingChannelId = null;
          _preparedChannelId = playerService.preparedChannelId;
        });
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(AppMessages.text(context, "预览已失效，原频道继续播放，请重新选择")),
          ),
        );
      }
      return;
    }

    // Cold selection may build large route sets; only that path yields a frame.
    final preparationClock = Stopwatch()..start();
    void recordPreparationPhase(String phase) {
      AppDiagnostics.instance.log('channel_selection_prepare_phase', {
        'channel': channel.name,
        'phase': phase,
        'elapsedMs': preparationClock.elapsedMilliseconds,
      });
    }

    await WidgetsBinding.instance.endOfFrame;
    if (!mounted || selectionGeneration != _channelSelectionGeneration) return;

    // Merge legacy manual groups into the hidden automatic alternatives.
    final groupMemberships = _failoverGroupIndex[channel.id];
    final failoverUrls = _automaticAlternativeUrls(
      channel,
      includeUnverified: true,
    );
    if (preferredUrl != null &&
        preferredUrl != channel.streamUrl &&
        !failoverUrls.contains(channel.streamUrl)) {
      failoverUrls.add(channel.streamUrl);
    }
    failoverUrls.remove(preferredUrl);
    if (groupMemberships != null && groupMemberships.isNotEmpty) {
      final groupId = groupMemberships.first.group.id;
      final memberIds = _failoverGroupMembers[groupId] ?? [];
      final channelById = <String, db.Channel>{};
      for (final c in _allChannels) {
        channelById[c.id] = c;
      }
      final manualUrls = memberIds
          .map((id) => channelById[id])
          .whereType<db.Channel>()
          .where((candidate) => _hasCompatibleQuality(channel, candidate))
          .map((candidate) => candidate.streamUrl)
          .where((url) => url != channel.streamUrl)
          .toList();
      for (final url in manualUrls) {
        if (!failoverUrls.contains(url)) failoverUrls.add(url);
      }
    }

    var requestedUrl = preferredUrl ?? channel.streamUrl;
    recordPreparationPhase('candidate_collection');
    try {
      await ref.read(sourceMaintenanceCoordinatorProvider).routeStates.priority(
        [requestedUrl, ...failoverUrls],
      );
    } catch (error, stack) {
      AppDiagnostics.instance.recordError(
        'selected_channel_route_sync',
        error,
        stack,
      );
      if (mounted && selectionGeneration == _channelSelectionGeneration) {
        setState(() => _pendingChannelId = null);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(AppMessages.text(context, "无法读取本地线路状态，请重试"))),
        );
      }
      return;
    }
    if (!mounted || selectionGeneration != _channelSelectionGeneration) return;
    recordPreparationPhase('route_state');
    final retired = await ref.read(databaseProvider).getBlockedStreamUrls();
    recordPreparationPhase('blocked_routes');
    failoverUrls.removeWhere((url) => retired.contains(canonicalRouteUrl(url)));
    if (retired.contains(canonicalRouteUrl(requestedUrl))) {
      if (failoverUrls.isEmpty) {
        setState(() => _pendingChannelId = null);
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(AppMessages.text(context, "该频道线路已全部淘汰，原频道继续播放")),
          ),
        );
        return;
      }
      requestedUrl = failoverUrls.removeAt(0);
    }

    bool switched;
    try {
      if (force && hasActivePlayback && _simpleMode) {
        await playerService.discardPreparedChannel();
        unawaited(
          playerService.play(
            requestedUrl,
            channelId: channel.id,
            epgChannelId: _getEpgId(channel),
            tvgId: channel.tvgId,
            channelName: channel.name,
            vanityName: _vanityNames[channel.id],
            originalName: channel.tvgName,
            failoverGroupUrls: failoverUrls,
            allowAudioOnly: _allowsAudioOnly(channel),
          ),
        );
        switched = true;
      } else {
        switched = hasActivePlayback
            ? await playerService.switchChannel(
                requestedUrl,
                channelId: channel.id,
                epgChannelId: _getEpgId(channel),
                tvgId: channel.tvgId,
                channelName: channel.name,
                vanityName: _vanityNames[channel.id],
                originalName: channel.tvgName,
                failoverGroupUrls: failoverUrls,
                allowAudioOnly: _allowsAudioOnly(channel),
                previewOnly: prepareOnly,
                preferRequestedRoute:
                    preferredUrl != null ||
                    (prepareOnly &&
                        channel.providerId !=
                            WebsiteChannelCatalogService.providerId &&
                        _verifiedRouteUrls.contains(
                          canonicalRouteUrl(channel.streamUrl),
                        )),
                onlyRequestedRoute: onlyRequestedRoute,
              )
            : true;
      }
    } catch (error, stackTrace) {
      AppDiagnostics.instance.recordError('channel_preload', error, stackTrace);
      switched = false;
    }
    if (force && !hasActivePlayback) {
      await playerService.discardPreparedChannel();
    }
    if (!hasActivePlayback) {
      final playback = playerService.play(
        requestedUrl,
        channelId: channel.id,
        epgChannelId: _getEpgId(channel),
        tvgId: channel.tvgId,
        channelName: channel.name,
        vanityName: _vanityNames[channel.id],
        originalName: channel.tvgName,
        failoverGroupUrls: failoverUrls,
        allowAudioOnly: _allowsAudioOnly(channel),
      );
      if (direct) {
        await playback;
        switched =
            playerService.currentChannelId == channel.id &&
            playerService.currentUrl != null;
      } else {
        unawaited(playback);
      }
    }
    if (!mounted || selectionGeneration != _channelSelectionGeneration) return;
    final currentIndex = ChannelListIdentity.indexOf(
      _filteredChannels,
      channel.id,
      (candidate) => candidate.id,
    );
    if (currentIndex < 0) {
      setState(() => _pendingChannelId = null);
      return;
    }
    if (!switched) {
      setState(() {
        _pendingChannelId = null;
        _preparedChannelId = null;
      });
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(AppMessages.text(context, "新频道暂时无法播放，已保留原频道")),
          duration: Duration(seconds: 3),
        ),
      );
      unawaited(_recoverChannelSources(channel, failedUrl: requestedUrl));
      return;
    }
    if (prepareOnly) {
      setState(() {
        _pendingChannelId = null;
        _preparedChannelId = channel.id;
      });
      return;
    }
    _finishChannelSelection(channel, guideRoute: requestedUrl);
  }

  void _finishChannelSelection(db.Channel channel, {String? guideRoute}) {
    if (ref.exists(serverEpgRuntimeProvider)) {
      unawaited(
        ref.read(serverEpgRuntimeProvider).service
            .requestGuideForRoute(
              guideRoute ?? channel.streamUrl,
              epgChannelId: _getEpgId(channel),
              programmeAt: DateTime.now().subtract(
                Duration(hours: _epgTimeshifts[channel.id] ?? 0),
              ),
            )
            .catchError((Object _) {}),
      );
    }
    final currentIndex = ChannelListIdentity.indexOf(
      _filteredChannels,
      channel.id,
      (candidate) => candidate.id,
    );
    if (currentIndex < 0) {
      setState(() => _pendingChannelId = null);
      return;
    }
    if (_selectedIndex >= 0 && _selectedIndex != currentIndex) {
      _previousChannelId = _previewChannel?.id;
    }
    setState(() {
      _pendingChannelId = null;
      _preparedChannelId = null;
      _selectedIndex = currentIndex;
      _previewChannel = channel;
    });
    _showInfoOverlay(channel, currentIndex);
    _saveSession();
  }

  Future<void> _recoverChannelSources(
    db.Channel channel, {
    String? failedUrl,
  }) async {
    if (!mounted ||
        channel.providerId != WebsiteChannelCatalogService.providerId)
      return;
    final generation = _channelSelectionGeneration;
    final identities = await ref.read(databaseProvider).publicCatalogChannelIds(
      [channel.id],
    );
    if (!mounted || generation != _channelSelectionGeneration) return;
    final catalogId = identities[channel.id];
    if (catalogId == null || catalogId.startsWith('manual-transfer:')) return;
    _recoverySelectionGeneration = generation;
    _recoveryLocalChannelId = channel.id;
    await _routeRecovery.request(catalogId, failedUrl ?? channel.streamUrl);
  }

  Future<void> _retryRecoveredChannel(
    String catalogId,
    List<RecoveryRoute> routes,
  ) async {
    final generation = _recoverySelectionGeneration;
    final localId = _recoveryLocalChannelId;
    if (!mounted ||
        generation != _channelSelectionGeneration ||
        localId == null ||
        routes.isEmpty)
      return;
    final service = ref.read(playerServiceProvider);
    final activeUrl = service.currentUrl;
    final activeChannelId = service.currentChannelId;
    final position = service.player.state.position;
    // Give an already recovering decoder time to demonstrate actual progress.
    // A healthy original/other channel must keep its video and audio ownership.
    await Future<void>.delayed(const Duration(seconds: 2));
    if (!mounted || generation != _channelSelectionGeneration) return;
    final retryMode = recoveryRetryMode(
      intendedChannelId: localId,
      activeChannelId: activeChannelId,
      activeChanged:
          activeUrl != service.currentUrl ||
          activeChannelId != service.currentChannelId,
      hasActiveUrl: activeUrl != null,
      playbackAdvancing:
          service.player.state.playing &&
          !service.player.state.buffering &&
          service.player.state.position > position,
    );
    if (retryMode == RecoveryRetryMode.none) return;
    final database = ref.read(databaseProvider);
    final identities = await database.publicCatalogChannelIds([localId]);
    if (!mounted ||
        generation != _channelSelectionGeneration ||
        identities[localId] != catalogId)
      return;
    _categoryCache.invalidate();
    await _loadGroupChannels(_selectedGroup, preserveScroll: true);
    if (!mounted || generation != _channelSelectionGeneration) return;
    final index = _filteredChannels.indexWhere(
      (channel) => channel.id == localId,
    );
    if (index < 0) return;
    await _selectChannel(
      index,
      force: retryMode == RecoveryRetryMode.restart,
      preferredUrl: routes.first.url,
      onlyRequestedRoute: true,
    );
  }

  Future<void> _changeChannelCategory(db.Channel channel) async {
    final urls = <String>{
      channel.streamUrl,
      ..._automaticAlternativeUrls(channel, includeUnverified: true),
    };
    final destination = await showDialog<ChannelCategoryDestination>(
      context: context,
      builder: (_) => ChannelCategoryPicker(
        channelName: _channelDisplayName(channel),
        existingGroups: [
          ..._structuredCategoryGroups,
          ..._manualCategories.values.map((d) => d.group),
        ],
      ),
    );
    if (!mounted || destination == null) return;
    _categoryCache.invalidate();
    _countryCache.invalidate();
    final database = ref.read(databaseProvider);
    final inventory = ref.read(sourceMaintenanceCoordinatorProvider).inventory;
    setState(() {
      for (final url in urls) {
        _manualCategories[url] = destination;
        _pendingManualCategories[url] = destination;
      }
      _pendingAutoplayGroup = null;
      _structuredCategoryGroups = {
        ..._structuredCategoryGroups,
        destination.group,
      }.toList();
      _groups = ChannelCategoryDestination.navigationCategories(
        _structuredCategoryGroups
            .map(ChannelCategoryDestination.fromGroup)
            .whereType<ChannelCategoryDestination>(),
      );
      _allChannels = moveChannelRows(_allChannels, urls, destination);
      _rebuildInternationalCountries({
        ..._internationalCountryCounts,
        if (destination.category == '国际') destination.country: 1,
      }, _selectedGroup);
      _applyFilters();
    });
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          AppMessages.text(context, "已移至 {0}", [destination.path.join(' / ')]),
        ),
        duration: const Duration(seconds: 3),
      ),
    );
    // Paint the local move first. Serialize writes so rapid edits cannot race.
    final painted = WidgetsBinding.instance.endOfFrame;
    _manualCategorySaveQueue = _manualCategorySaveQueue.then((_) async {
      await painted;
      try {
        await database.setManualChannelCategory(urls, destination);
        for (final url in urls) {
          if (identical(_pendingManualCategories[url], destination)) {
            _pendingManualCategories.remove(url);
          }
        }
        unawaited(inventory.flushEvents());
      } catch (error, stack) {
        AppDiagnostics.instance.recordError(
          'manual_channel_category',
          error,
          stack,
        );
        final saved = await ManualChannelCategory.load();
        for (final url in urls) {
          if (identical(_pendingManualCategories[url], destination)) {
            _pendingManualCategories.remove(url);
            final restored = saved[url];
            if (restored == null) {
              _manualCategories.remove(url);
            } else {
              _manualCategories[url] = restored;
            }
          }
        }
        if (!mounted) return;
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(AppMessages.text(context, "分类保存失败，请重试"))),
        );
        unawaited(_loadGroupChannels(_selectedGroup, preserveScroll: true));
      }
    });
    await _manualCategorySaveQueue;
  }

  Future<void> _showCurrentRouteMenu(Offset position) async {
    final service = ref.read(playerServiceProvider);
    final currentUrl = service.currentUrl;
    final menuChannel = _previewChannel;
    if (currentUrl == null) return;
    final alternatives = service.currentAlternativeUrls
        .where((url) => url != currentUrl)
        .toList();
    final overlay = Overlay.of(context).context.findRenderObject() as RenderBox;
    final choice = await showMenu<int>(
      context: context,
      color: BobTvPalette.raised,
      elevation: 20,
      shadowColor: Colors.black54,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(20),
        side: const BorderSide(color: BobTvPalette.outline),
      ),
      constraints: BoxConstraints(
        minWidth: (MediaQuery.sizeOf(context).width - 32).clamp(0.0, 340.0),
        maxWidth: (MediaQuery.sizeOf(context).width - 32).clamp(0.0, 380.0),
        maxHeight: MediaQuery.sizeOf(context).height * .75,
      ),
      position: RelativeRect.fromLTRB(
        position.dx,
        position.dy,
        overlay.size.width - position.dx,
        overlay.size.height - position.dy,
      ),
      items: [
        _routeMenuHeader(
          _previewChannel == null
              ? '当前频道'
              : _channelDisplayName(_previewChannel!),
          alternatives.length + 1,
        ),
        if (_previewChannel != null)
          _routeMenuAction(
            -2,
            _favoritedChannelIds.contains(_previewChannel!.id)
                ? Icons.star_rounded
                : Icons.star_outline_rounded,
            _favoritedChannelIds.contains(_previewChannel!.id)
                ? '取消收藏'
                : '加入收藏',
            _favoritedChannelIds.contains(_previewChannel!.id)
                ? '一键取消，支持撤销'
                : '一键保存到我的收藏',
            favorite: true,
          ),
        if (_previewChannel != null)
          _routeMenuAction(-8, Icons.folder_open_rounded, '管理收藏夹', '分别设置所属收藏夹'),
        const PopupMenuDivider(height: 14),
        if (menuChannel != null)
          _routeMenuAction(-5, Icons.folder_open_rounded, '变更分类', '选择地区和子分类'),
        if (menuChannel != null)
          _routeMenuAction(-6, Icons.merge_rounded, '合并频道', '跨分类选择同内容频道'),
        if (menuChannel != null)
          _routeMenuAction(
            -7,
            Icons.drive_file_move_rounded,
            '转移线路到…',
            '将当前线路移入其他频道',
          ),
        _routeMenuAction(
          -3,
          Icons.skip_next_rounded,
          '切换到下一条线路',
          '先检查线路，成功后切换',
          enabled: alternatives.isNotEmpty,
        ),
        if (alternatives.isEmpty) _routeMenuEmpty(),
        if (Platform.isMacOS)
          _routeMenuAction(
            -4,
            Icons.tune_rounded,
            service.compatibilityDecoding ? '恢复自动解码' : '使用兼容解码',
            '排查当前线路的视频闪屏',
          ),
        const PopupMenuDivider(height: 14),
        _routeMenuAction(
          -1,
          Icons.block_rounded,
          '淘汰当前线路',
          '立即停播并尝试下一条',
          danger: true,
        ),
      ],
    );
    if (!mounted || choice == null) return;
    if (choice == -7 &&
        menuChannel != null &&
        service.currentUrl == currentUrl) {
      await _transferChannelRoute(menuChannel, currentUrl);
      return;
    }
    if (choice == -6 && menuChannel != null) {
      await _mergeChannel(menuChannel);
      return;
    }
    if (choice == -5 && menuChannel != null) {
      await _changeChannelCategory(menuChannel);
      return;
    }
    if (service.currentUrl != currentUrl) return;
    if (choice == -8) {
      final channel = _previewChannel;
      if (channel != null) await _showFavoriteListSheet(channel);
      return;
    }
    if (choice == -2) {
      final channel = _previewChannel;
      if (channel != null) await _handleRouteMenuFavorite(channel);
      return;
    }
    if (choice == -1) {
      await _retireCurrentRoute(currentUrl);
      return;
    }
    if (choice == -4) {
      final enabled = !service.compatibilityDecoding;
      final changed = await service.setCompatibilityDecoding(enabled);
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            changed
                ? (enabled ? '已使用兼容解码，请观察画面' : '已恢复自动解码')
                : AppMessages.text(context, "解码方式切换失败"),
          ),
        ),
      );
      return;
    }
    final channelId = _previewChannel?.id ?? service.currentChannelId ?? '';
    final selectedUrl = _nextManualRoute(channelId, currentUrl, alternatives);
    if (selectedUrl == null) {
      _showManualRoutesExhausted();
      return;
    }
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(content: Text(AppMessages.text(context, "正在检查所选线路…"))),
    );
    final switched = await service.switchCurrentRoute(
      selectedUrl,
      onlyRequestedRoute: true,
    );
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          switched
              ? AppMessages.text(context, "已切换到可播放线路")
              : AppMessages.text(context, "候选线路不可用，已保留当前画面"),
        ),
      ),
    );
  }

  Future<void> _mergeChannel(db.Channel channel) async {
    final plan = await showDialog<ChannelMergePlan>(
      context: context,
      barrierDismissible: false,
      builder: (_) => ChannelMergeDialog(
        database: ref.read(databaseProvider),
        channel: channel,
        seedUrls: [
          channel.streamUrl,
          ..._automaticAlternativeUrls(channel, includeUnverified: true),
        ],
      ),
    );
    if (!mounted || plan == null) return;
    ++_channelSelectionGeneration;
    final service = ref.read(playerServiceProvider);
    await service.discardPreparedChannel();
    final main = _previewChannel;
    setState(() {
      _pendingChannelId = null;
      _preparedChannelId = null;
      for (final url in plan.urls) {
        _manualCategories.remove(url);
        _pendingManualCategories.remove(url);
      }
      if (main != null && plan.urls.contains(main.streamUrl)) {
        _previewChannel = main.copyWith(
          name: plan.name,
          groupTitle: Value(plan.group),
          tvgId: Value(plan.epgId),
          tvgName: Value(plan.name),
        );
      }
    });
    await _loadGroupChannels(_selectedGroup, preserveScroll: true);
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          AppMessages.text(context, "已合并为“{0}”，公共线路在后台同步", [plan.name]),
        ),
        duration: const Duration(seconds: 3),
      ),
    );
    unawaited(
      ref.read(sourceMaintenanceCoordinatorProvider).inventory.flushEvents(),
    );
    if (_previewChannel != null) {
      await service.updateFailoverAlternatives(
        _automaticAlternativeUrls(_previewChannel!, includeUnverified: true),
      );
    }
  }

  Future<void> _transferChannelRoute(db.Channel channel, String url) async {
    final sourceKey = _automaticChannelKey(channel);
    final result = await showDialog<ChannelRouteTransfer>(
      context: context,
      barrierDismissible: false,
      builder: (_) => ChannelRouteTransferDialog(
        database: ref.read(databaseProvider),
        channel: channel,
        routeUrl: url,
      ),
    );
    if (!mounted || result == null) return;
    ++_channelSelectionGeneration;
    final service = ref.read(playerServiceProvider);
    final affectedMain = service.currentUrl == url;
    _manualCategories.remove(result.url);
    _pendingManualCategories.remove(result.url);
    _cardRouteSelection.remove(channel.id);
    setState(() {
      _pendingChannelId = null;
      _preparedChannelId = null;
    });
    // Cancel an in-flight card request before it can commit the old owner.
    await service.discardPreparedChannel();
    unawaited(
      ref.read(sourceMaintenanceCoordinatorProvider).inventory.flushEvents(),
    );
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          AppMessages.text(context, "线路已转移至“{0}”，{1}", [
            result.name,
            result.shared ? '公共线路在后台同步' : '私有线路仅保存到本机',
          ]),
        ),
        duration: const Duration(seconds: 3),
      ),
    );
    final replacement = service.handleTransferredRoute(result.url);
    await _loadGroupChannels(_selectedGroup, preserveScroll: true);
    await ref.read(streamAlternativesProvider).rebuildForChannels(_allChannels);
    service.routeOwnershipIndexUpdated();
    await replacement;
    if (!mounted) return;
    if (affectedMain) {
      final index = _filteredChannels.indexWhere(
        (c) =>
            c.streamUrl == service.currentUrl ||
            (_automaticChannelKey(c) == sourceKey && c.streamUrl != result.url),
      );
      setState(() {
        _selectedIndex = index;
        _previewChannel = index < 0 ? null : _filteredChannels[index];
      });
    }
    if (_previewChannel != null)
      await service.updateFailoverAlternatives(
        _automaticAlternativeUrls(_previewChannel!, includeUnverified: true),
      );
  }

  Future<void> _showCardRouteMenu(db.Channel channel, Offset position) async {
    final service = ref.read(playerServiceProvider);
    final urls = <String>[
      channel.streamUrl,
      ..._automaticAlternativeUrls(channel, includeUnverified: true),
    ].where((url) => url.isNotEmpty).toSet().toList();
    final lastUrl =
        service.currentChannelId == channel.id && service.currentUrl != null
        ? service.currentUrl!
        : service.preparedChannelId == channel.id
        ? service.preparedChannelUrl ?? channel.streamUrl
        : _cardRouteSelection[channel.id] ?? channel.streamUrl;
    final alternatives = urls.where((url) => url != lastUrl).toList();
    final overlay = Overlay.of(context).context.findRenderObject() as RenderBox;
    final choice = await showMenu<int>(
      context: context,
      color: BobTvPalette.raised,
      elevation: 20,
      shadowColor: Colors.black54,
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(20),
        side: const BorderSide(color: BobTvPalette.outline),
      ),
      constraints: BoxConstraints(
        minWidth: (MediaQuery.sizeOf(context).width - 32).clamp(0.0, 340.0),
        maxWidth: (MediaQuery.sizeOf(context).width - 32).clamp(0.0, 380.0),
        maxHeight: MediaQuery.sizeOf(context).height * .75,
      ),
      position: RelativeRect.fromLTRB(
        position.dx,
        position.dy,
        overlay.size.width - position.dx,
        overlay.size.height - position.dy,
      ),
      items: [
        _routeMenuHeader(_channelDisplayName(channel), urls.length),
        _routeMenuAction(
          -2,
          _favoritedChannelIds.contains(channel.id)
              ? Icons.star_rounded
              : Icons.star_outline_rounded,
          _favoritedChannelIds.contains(channel.id) ? '取消收藏' : '加入收藏',
          _favoritedChannelIds.contains(channel.id) ? '一键取消，支持撤销' : '一键保存到我的收藏',
          favorite: true,
        ),
        _routeMenuAction(-8, Icons.folder_open_rounded, '管理收藏夹', '分别设置所属收藏夹'),
        const PopupMenuDivider(height: 14),
        _routeMenuAction(-5, Icons.folder_open_rounded, '变更分类', '选择地区和子分类'),
        _routeMenuAction(-6, Icons.merge_rounded, '合并频道', '跨分类选择同内容频道'),
        _routeMenuAction(
          -7,
          Icons.drive_file_move_rounded,
          '转移线路到…',
          '将这条线路移入其他频道',
        ),
        _routeMenuAction(
          -3,
          Icons.skip_next_rounded,
          '切换到下一条线路',
          '在卡片中预览下一条',
          enabled: alternatives.isNotEmpty,
        ),
        if (alternatives.isEmpty) _routeMenuEmpty(),
        if (Platform.isMacOS)
          _routeMenuAction(
            -4,
            Icons.tune_rounded,
            service.compatibilityDecoding ? '恢复自动解码' : '使用兼容解码',
            '排查卡片与主画面闪屏',
          ),
        const PopupMenuDivider(height: 14),
        _routeMenuAction(
          -1,
          Icons.block_rounded,
          '淘汰当前线路',
          '从候选线路中移除',
          enabled: lastUrl.isNotEmpty,
          danger: true,
        ),
      ],
    );
    if (!mounted || choice == null) return;
    if (choice == -7) {
      await _transferChannelRoute(channel, lastUrl);
      return;
    }
    if (choice == -6) {
      await _mergeChannel(channel);
      return;
    }
    if (choice == -5) {
      await _changeChannelCategory(channel);
      return;
    }
    if (choice == -4) {
      final enabled = !service.compatibilityDecoding;
      final changed = await service.setCompatibilityDecoding(enabled);
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            changed
                ? (enabled ? '已使用兼容解码，请观察画面' : '已恢复自动解码')
                : AppMessages.text(context, "解码方式切换失败"),
          ),
        ),
      );
      return;
    }
    if (choice == -2) {
      await _handleRouteMenuFavorite(channel);
      return;
    }
    if (choice == -8) {
      await _showFavoriteListSheet(channel);
      return;
    }
    if (choice == -1) {
      if (service.currentUrl == lastUrl) {
        await _retireCurrentRoute(lastUrl);
        return;
      }
      final confirmed = await showDialog<bool>(
        context: context,
        builder: (context) => AlertDialog(
          title: Text(AppMessages.text(context, "淘汰这条线路？")),
          content: Text(
            AppMessages.text(context, "将屏蔽这个信号地址，其他线路会保留。此操作无法在界面中撤销。"),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(context, false),
              child: Text(AppMessages.text(context, "取消")),
            ),
            FilledButton(
              onPressed: () => Navigator.pop(context, true),
              child: Text(AppMessages.text(context, "确认淘汰")),
            ),
          ],
        ),
      );
      if (confirmed != true || !mounted) return;
      final channelKey = _automaticChannelKey(channel);
      if (service.preparedChannelId == channel.id) {
        await service.discardPreparedChannel();
      }
      final deleted = await ref
          .read(databaseProvider)
          .blockAndDeleteStreamUrl(
            lastUrl,
            reason: 'user_reported_wrong_content',
          );
      _cardRouteSelection.remove(channel.id);
      if (!mounted) return;
      await _loadGroupChannels(_selectedGroup, preserveScroll: true);
      if (!mounted) return;
      final replacement = _filteredChannels.indexWhere(
        (candidate) => _automaticChannelKey(candidate) == channelKey,
      );
      final canTryNext = replacement >= 0 && alternatives.isNotEmpty;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            !canTryNext
                ? AppMessages.text(context, "已淘汰线路，当前频道没有其他候选线路")
                : AppMessages.text(context, "已淘汰线路，正在尝试下一条线路，移除 {0} 条重复记录", [
                    deleted,
                  ]),
          ),
        ),
      );
      if (canTryNext) {
        await _selectChannel(
          replacement,
          preferredUrl: alternatives.first,
          onlyRequestedRoute: false,
        );
      }
      return;
    }
    final selectedUrl = _nextManualRoute(channel.id, lastUrl, alternatives);
    if (selectedUrl == null) {
      _showManualRoutesExhausted();
      return;
    }
    final currentIndex = _filteredChannels.indexWhere(
      (item) => item.id == channel.id,
    );
    if (currentIndex < 0) return;
    await _selectChannel(
      currentIndex,
      preferredUrl: selectedUrl,
      onlyRequestedRoute: true,
    );
  }

  String? _nextManualRoute(
    String channelId,
    String currentUrl,
    Iterable<String> alternatives,
  ) {
    final tracker = ref.read(streamHealthTrackerProvider);
    final next = _manualRouteCycle.chooseNext(
      channelKey: channelId,
      currentUrl: currentUrl,
      candidates: alternatives,
      score: tracker.getScore,
    );
    if (next != null && currentUrl.isNotEmpty) {
      tracker.recordManualSkip(currentUrl);
    }
    return next;
  }

  void _showManualRoutesExhausted() {
    ScaffoldMessenger.of(context)
      ..hideCurrentSnackBar()
      ..showSnackBar(
        SnackBar(
          content: Text(AppMessages.text(context, "候选线路本轮已试完，稍后可重新尝试")),
          duration: Duration(seconds: 3),
        ),
      );
  }

  Future<void> _handleRouteMenuFavorite(db.Channel channel) async {
    if (_favoriteActionsPending.contains(channel.id)) return;
    setState(() => _favoriteActionsPending.add(channel.id));
    final database = ref.read(databaseProvider);
    final wasFavorite = _favoritedChannelIds.contains(channel.id);
    try {
      await WidgetsBinding.instance.endOfFrame;
      if (!mounted) return;
      await toggleChannelFavorite(
        context: context,
        database: database,
        channelId: channel.id,
        isFavorite: wasFavorite,
        onChanged: _refreshFavoriteState,
      );
    } finally {
      if (mounted) setState(() => _favoriteActionsPending.remove(channel.id));
    }
  }

  Future<void> _refreshFavoriteState() async {
    if (!mounted) return;
    final database = ref.read(databaseProvider);
    final ids = await database.getAllFavoritedChannelIds();
    final lists = await database.getAllFavoriteLists();
    if (!mounted) return;
    setState(() {
      _favoritedChannelIds = ids;
      _favoriteLists = lists;
      _applyFilters();
    });
    if (_selectedGroup == 'Favorites' || _selectedGroup.startsWith('fav:')) {
      await _loadGroupChannels(_selectedGroup, preserveScroll: true);
    }
  }

  PopupMenuItem<int> _routeMenuHeader(String channelName, int routeCount) {
    return PopupMenuItem<int>(
      enabled: false,
      height: 72,
      child: Row(
        children: [
          Container(
            width: 38,
            height: 38,
            decoration: BoxDecoration(
              color: const Color(0xFF9BB5FF).withValues(alpha: 0.18),
              borderRadius: BorderRadius.circular(12),
            ),
            child: const Icon(
              Icons.live_tv_rounded,
              color: BobTvPalette.accent,
              size: 20,
            ),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              mainAxisAlignment: MainAxisAlignment.center,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: [
                Text(
                  channelName,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    color: Colors.white,
                    fontSize: 16,
                    fontWeight: FontWeight.w700,
                  ),
                ),
                const SizedBox(height: 3),
                Text(
                  AppMessages.text(context, "{0} 条候选线路", [routeCount]),
                  style: const TextStyle(
                    color: BobTvPalette.muted,
                    fontSize: 12,
                  ),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  PopupMenuItem<int> _routeMenuAction(
    int value,
    IconData icon,
    String title,
    String subtitle, {
    bool enabled = true,
    bool danger = false,
    bool favorite = false,
  }) {
    final accent = danger
        ? const Color(0xFFFFA4A4)
        : favorite
        ? const Color(0xFFFFD36B)
        : BobTvPalette.accent;
    return PopupMenuItem<int>(
      value: value,
      enabled: enabled,
      height: 62,
      child: Opacity(
        opacity: enabled ? 1 : 0.45,
        child: Row(
          children: [
            Container(
              width: 34,
              height: 34,
              decoration: BoxDecoration(
                color: accent.withValues(alpha: 0.13),
                borderRadius: BorderRadius.circular(10),
              ),
              child: Icon(icon, color: accent, size: 19),
            ),
            const SizedBox(width: 12),
            Expanded(
              child: Column(
                mainAxisAlignment: MainAxisAlignment.center,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Text(
                    title,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      color: Colors.white,
                      fontSize: 14,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  const SizedBox(height: 3),
                  Text(
                    subtitle,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                      color: BobTvPalette.muted,
                      fontSize: 11,
                    ),
                  ),
                ],
              ),
            ),
            if (value == -3)
              const Icon(
                Icons.chevron_right_rounded,
                color: BobTvPalette.muted,
                size: 20,
              ),
          ],
        ),
      ),
    );
  }

  PopupMenuItem<int> _routeMenuEmpty() => PopupMenuItem<int>(
    enabled: false,
    height: 46,
    child: Text(
      AppMessages.text(context, "暂无其他候选线路"),
      style: TextStyle(color: BobTvPalette.muted, fontSize: 12),
    ),
  );

  Future<void> _retireCurrentRoute(String currentUrl) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: Text(AppMessages.text(context, "淘汰当前线路？")),
        content: Text(
          AppMessages.text(context, "将屏蔽这个信号地址，其他线路会保留。此操作无法在界面中撤销。"),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(context, false),
            child: Text(AppMessages.text(context, "取消")),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(context, true),
            child: Text(AppMessages.text(context, "确认淘汰")),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    final service = ref.read(playerServiceProvider);
    if (service.currentUrl != currentUrl) return;
    final channelKey = _automaticKeyByChannelId[service.currentChannelId];
    service.rejectCurrentRoute();
    final alternatives = service.retirementAlternativeUrls;
    await service.stop();
    final deleted = await ref
        .read(databaseProvider)
        .blockAndDeleteStreamUrl(
          currentUrl,
          reason: 'user_reported_wrong_content',
        );
    unawaited(
      ref
          .read(sourceMaintenanceCoordinatorProvider)
          .inventory
          .reportRetirement(currentUrl),
    );
    final switched =
        alternatives.isNotEmpty &&
        await service.playRetirementReplacement(
          alternatives.first,
          alternatives.skip(1).toList(),
        );
    if (alternatives.isEmpty) {
      service.routeSearchProgress.value = const RouteSearchProgress(
        stage: '当前频道没有其他候选线路',
        index: 0,
        total: 0,
      );
      service.onSourcesExhausted?.call(_previewChannel?.name ?? '');
    }
    if (!mounted) return;
    await _loadGroupChannels(_selectedGroup, preserveScroll: true);
    await ref.read(streamAlternativesProvider).rebuildForChannels(_allChannels);
    if (!mounted) return;
    final activeUrl = service.currentUrl;
    final replacement = _filteredChannels.indexWhere(
      (channel) =>
          channel.streamUrl == activeUrl ||
          (channelKey?.isNotEmpty == true &&
              _automaticChannelKey(channel) == channelKey),
    );
    setState(() {
      _selectedIndex = replacement;
      _previewChannel = replacement < 0 ? null : _filteredChannels[replacement];
    });
    ScaffoldMessenger.of(context).showSnackBar(
      SnackBar(
        content: Text(
          switched
              ? AppMessages.text(context, "已淘汰当前线路，正在尝试下一条线路，移除 {0} 条重复记录", [
                  deleted,
                ])
              : AppMessages.text(context, "已淘汰当前线路，暂无可用的候选线路"),
        ),
      ),
    );
  }

  /// Toggle between current channel and the last channel.
  void _goBackChannel() {
    final previousId = _previousChannelId;
    if (previousId == null) return;
    final index = ChannelListIdentity.indexOf(
      _filteredChannels,
      previousId,
      (channel) => channel.id,
    );
    if (index >= 0) unawaited(_selectChannel(index));
  }

  void _showInfoOverlay(db.Channel channel, int index) {
    setState(() => _showOverlay = true);

    // Reset auto-hide timer
    _overlayTimer?.cancel();
    _overlayTimer = Timer(const Duration(seconds: 5), () {
      if (mounted) setState(() => _showOverlay = false);
    });
  }

  Future<void> _goFullscreen(db.Channel channel) async {
    await _openPlayer(channel);
  }

  Future<void> _openPlayer(
    db.Channel channel, {
    bool startFullscreen = true,
  }) async {
    if (_playerRouteOpen || !mounted) return;
    final fullscreenChannels = ChannelListIdentity.includingCurrent(
      _filteredChannels,
      channel,
      (c) => c.id,
    );
    final currentIndex = ChannelListIdentity.indexOf(
      fullscreenChannels,
      channel.id,
      (c) => c.id,
    );
    final channelMaps = fullscreenChannels
        .map(
          (c) => <String, dynamic>{
            'id': c.id,
            'providerId': c.providerId,
            'name': _channelDisplayName(c),
            'originalName': c.name,
            'streamUrl': c.streamUrl,
            'tvgLogo': c.tvgLogo,
            'tvgId': c.tvgId,
            'tvgName': c.tvgName,
            'groupTitle': c.groupTitle,
            'streamType': c.streamType,
            'epgId': _getEpgId(c),
            'epgChannelId': _getEpgId(c),
            'epgTimeshift': _epgTimeshifts[c.id] ?? 0,
            'vanityName': _vanityNames[c.id],
            'alternativeUrls': _automaticAlternativeUrls(c),
          },
        )
        .toList();
    AppDiagnostics.instance.log('fullscreen_channel_context', {
      'channelId': channel.id,
      'channel': channel.name,
      'epgId': channelMaps[currentIndex]['epgId'],
      'currentIndex': currentIndex,
      'startFullscreen': startFullscreen,
    });
    _playerRouteOpen = true;
    try {
      await context.push(
        '/player',
        extra: {
          'streamUrl': channel.streamUrl,
          'channelName': _channelDisplayName(channel),
          'channelLogo': channel.tvgLogo,
          'alternativeUrls': _automaticAlternativeUrls(channel),
          'channels': channelMaps,
          'currentIndex': currentIndex,
          'startFullscreen': startFullscreen,
        },
      );
    } finally {
      _playerRouteOpen = false;
    }
    if (mounted) {
      final activeId = ref.read(playerServiceProvider).currentChannelId;
      final activeChannel = fullscreenChannels
          .where((c) => c.id == activeId)
          .firstOrNull;
      if (activeChannel != null) {
        setState(() {
          _previewChannel = activeChannel;
          _selectedIndex = _filteredChannels.indexWhere(
            (c) => c.id == activeId,
          );
        });
        unawaited(
          _inlineProgrammePreview.select(
            channelId: activeChannel.id,
            epgChannelId: _getEpgId(activeChannel),
            timeshiftHours: _epgTimeshifts[activeChannel.id] ?? 0,
          ),
        );
        if (PlatformInfo.isMobile) {
          _mobileRecentIds = [
            activeChannel.id,
            ..._mobileRecentIds.where((id) => id != activeChannel.id),
          ].take(50).toList();
          final prefs = await SharedPreferences.getInstance();
          await prefs.setStringList(
            'mobile_recent_channel_ids',
            _mobileRecentIds,
          );
        }
        await _saveSession();
      }
      if (!mounted) return;
      final database = ref.read(databaseProvider);
      final favIds = await database.getAllFavoritedChannelIds();
      final lists = await database.getAllFavoriteLists();
      if (!mounted) return;
      setState(() {
        _favoritedChannelIds = favIds;
        _favoriteLists = lists;
        _applyFilters();
      });
      if (_selectedGroup == 'Favorites' || _selectedGroup.startsWith('fav:')) {
        await _loadGroupChannels(_selectedGroup, preserveScroll: true);
      }
    }
  }

  // ---------------------------------------------------------------------------
  // EPG helpers
  // ---------------------------------------------------------------------------

  /// Get the effective EPG channel ID: mapped ID takes priority, then tvgId, then name match.
  String? _getEpgId(db.Channel channel) {
    final mapped = _epgMappings[channel.id];
    if (mapped == '') return null;
    if (mapped != null &&
        mapped.isNotEmpty &&
        _acceptsEpgForChannel(channel, mapped)) {
      return mapped;
    }
    if (channel.providerId == WebsiteChannelCatalogService.providerId)
      return null;
    if (channel.tvgId != null && channel.tvgId!.isNotEmpty) {
      final prefixed = _rawToPrefixedEpg[channel.tvgId!.toLowerCase()];
      if (prefixed != null && _acceptsEpgForChannel(channel, prefixed)) {
        return prefixed;
      }
    }
    // Fallback: match by normalized channel name against EPG display names
    final normName = _normalizeForEpgMatch(channel.name);
    if (normName.isNotEmpty) {
      final byName = _epgNameToId[normName];
      if (byName != null && _acceptsEpgForChannel(channel, byName)) {
        return byName;
      }
    }
    // Fallback: match by broadcast call sign (WABC, WCBS, etc.)
    final callSign = _extractCallSign(channel.name, channel.tvgId);
    if (callSign != null) {
      final byCs = _epgCallSignToId[callSign];
      if (byCs != null) return byCs;
    }
    return null;
  }

  bool _acceptsEpgForChannel(db.Channel channel, String epgId) {
    if (channel.providerId == WebsiteChannelCatalogService.providerId)
      return true;
    final channelService =
        ChannelNameNormalizer.cctvSportsServiceKey(channel.name) ??
        ChannelNameNormalizer.cctvSportsServiceKey(channel.tvgName ?? '') ??
        ChannelNameNormalizer.cctvSportsServiceKey(channel.tvgId ?? '');
    if (channelService == null) return true;
    final epgService =
        _epgSportsServiceById[epgId] ??
        ChannelNameNormalizer.cctvSportsServiceKey(epgId);
    return channelService == epgService;
  }

  String _getProviderName(String providerId) {
    for (final p in _providers) {
      if (p.id == providerId) return p.name;
    }
    return '';
  }

  String? _getChannelNowPlaying(db.Channel channel) {
    final epgId = _getEpgId(channel);
    if (epgId == null) return null;
    final match = _nowPlaying.where((p) => p.epgChannelId == epgId).toList();
    return match.isNotEmpty ? match.first.title : null;
  }

  /// What is on now for a channel on screen, fetched if it is not stored.
  String? _shownNowPlaying(db.Channel channel) {
    _needProgrammes(channel);
    return _getChannelNowPlaying(channel);
  }

  void _needProgrammes(db.Channel channel) {
    final epgId = _getEpgId(channel);
    if (epgId != null) ref.read(databaseProvider).programmeLoader?.need(epgId);
  }

  bool _hasProgrammeGuide(db.Channel channel) {
    final end = _epgProgrammeEnds[_getEpgId(channel)];
    if (end == null) return false;
    final effectiveNow = DateTime.now().subtract(
      Duration(hours: _epgTimeshifts[channel.id] ?? 0),
    );
    return end.isAfter(effectiveNow);
  }

  /// Display name for a channel — vanity name if set, otherwise original name.
  String _channelDisplayName(db.Channel channel) =>
      _vanityNames[channel.id] ?? channel.name;

  bool _allowsAudioOnly(db.Channel channel) =>
      ChannelCategoryClassifier.isRadioChannel(
        name: channel.name,
        groupTitle: channel.groupTitle,
        tvgId: channel.tvgId,
        streamUrl: channel.streamUrl,
      );

  /// Get failover alternative details for a channel (for debug dialog).
  List<AlternativeDetail> _getFailoverAlts(db.Channel channel) {
    try {
      return ref
          .read(streamAlternativesProvider)
          .getAlternativeDetails(
            channelId: channel.id,
            epgChannelId: _getEpgId(channel),
            tvgId: channel.tvgId,
            channelName: channel.name,
            vanityName: _vanityNames[channel.id],
            originalName: channel.tvgName,
            excludeUrl: channel.streamUrl,
          );
    } catch (_) {
      return [];
    }
  }

  /// All current/upcoming programme titles for a channel (for search).
  List<String> _getChannelProgrammeTitles(db.Channel channel) {
    final epgId = _getEpgId(channel);
    if (epgId == null) return const [];
    return _nowPlaying
        .where((p) => p.epgChannelId == epgId)
        .map((p) => p.title)
        .toList();
  }

  db.EpgProgramme? _getEpgProgramme(db.Channel channel) {
    final epgId = _getEpgId(channel);
    if (epgId == null) return null;
    final shift = _epgTimeshifts[channel.id] ?? 0;
    final adjusted = DateTime.now().subtract(Duration(hours: shift));
    final matches = _nowPlaying
        .where(
          (p) =>
              p.epgChannelId == epgId &&
              !p.start.isAfter(adjusted) &&
              p.stop.isAfter(adjusted),
        )
        .toList();
    return matches.isNotEmpty ? matches.first : null;
  }

  db.EpgProgramme? _getNextProgramme(db.Channel channel) {
    final epgId = _getEpgId(channel);
    if (epgId == null) return null;
    final current = _getEpgProgramme(channel);
    if (current == null) return null;
    final matches = _nowPlaying
        .where(
          (p) => p.epgChannelId == epgId && !p.start.isBefore(current.stop),
        )
        .toList();
    matches.sort((a, b) => a.start.compareTo(b.start));
    return matches.isNotEmpty ? matches.first : null;
  }

  String _formatTime(DateTime dt) {
    if (_use24HourTime) {
      return '${dt.hour.toString().padLeft(2, '0')}:${dt.minute.toString().padLeft(2, '0')}';
    }
    final h = dt.hour > 12 ? dt.hour - 12 : (dt.hour == 0 ? 12 : dt.hour);
    final m = dt.minute.toString().padLeft(2, '0');
    final ampm = dt.hour >= 12 ? 'PM' : 'AM';
    return '$h:$m $ampm';
  }

  String? _programmeTimeRange(db.EpgProgramme? p, {int timeshiftHours = 0}) {
    if (p == null) return null;
    final shift = Duration(hours: timeshiftHours);
    return '${_formatTime(p.start.add(shift))} - ${_formatTime(p.stop.add(shift))}';
  }

  /// Parse XMLTV episode-num into readable label (e.g. "S2 E5").
  String? _parseEpisodeLabel(String? episodeNum) {
    if (episodeNum == null || episodeNum.isEmpty) return null;
    final se = _parseSeasonEpisode(episodeNum);
    if (se != null) return 'S${se.$1} E${se.$2}';
    return episodeNum;
  }

  /// Parse episode string into (season, episode) integers.
  (int, int)? _parseSeasonEpisode(String? episodeNum) {
    if (episodeNum == null || episodeNum.isEmpty) return null;
    final seFmt = RegExp(r'S(\d+)\s*E(\d+)', caseSensitive: false);
    final seMatch = seFmt.firstMatch(episodeNum);
    if (seMatch != null) {
      return (int.parse(seMatch.group(1)!), int.parse(seMatch.group(2)!));
    }
    final nsFmt = RegExp(r'^(\d+)\.(\d+)');
    final nsMatch = nsFmt.firstMatch(episodeNum);
    if (nsMatch != null) {
      return (
        int.parse(nsMatch.group(1)!) + 1,
        int.parse(nsMatch.group(2)!) + 1,
      );
    }
    return null;
  }

  /// Build IMDB URL — exact if IMDB ID cached, otherwise search fallback.
  String _imdbUrl(String title, String? episodeNum) {
    final imdbId = _imdbIdCache[title.toLowerCase()];
    if (imdbId != null) {
      final se = _parseSeasonEpisode(episodeNum);
      if (se != null) {
        return 'https://www.imdb.com/title/$imdbId/episodes/?season=${se.$1}';
      }
      return 'https://www.imdb.com/title/$imdbId/';
    }
    return 'https://www.imdb.com/find/?q=${Uri.encodeComponent(title)}&s=tt&ttype=tv';
  }

  /// Resolve IMDB ID for a show via TMDB (cached, background).
  Future<void> _resolveImdbId(String title) async {
    final key = title.toLowerCase();
    if (_imdbIdCache.containsKey(key)) return;
    _imdbIdCache[key] = null; // mark in-progress
    try {
      final keys = ref.read(showsApiKeysProvider);
      if (!keys.hasTmdbKey) return;
      final tmdb = TmdbClient(apiKey: keys.tmdbApiKey);
      final results = await tmdb.searchTv(title);
      if (results.isEmpty) return;
      final detail = await tmdb.getTvShow(results.first.id);
      if (detail.imdbId != null && detail.imdbId!.isNotEmpty) {
        _imdbIdCache[key] = detail.imdbId;
        if (mounted) setState(() {});
      }
    } catch (_) {}
  }

  void _resetGuideIdleTimer(DateTime dayStart) {
    _guideIdleTimer?.cancel();
    _guideIdleTimer = Timer(const Duration(seconds: 10), () {
      if (!mounted || !_guideScrollController.hasClients) return;
      final now = DateTime.now();
      // Scroll to 30 minutes before now
      final targetMin = now.difference(dayStart).inMinutes - 30;
      final target = (targetMin * _pixelsPerMinute).clamp(
        0.0,
        _guideScrollController.position.maxScrollExtent,
      );
      _guideScrollController.animateTo(
        target,
        duration: const Duration(milliseconds: 400),
        curve: Curves.easeOut,
      );
    });
  }

  // ---------------------------------------------------------------------------
  // Keyboard navigation
  // ---------------------------------------------------------------------------

  KeyEventResult _handleKeyEvent(KeyEvent event) {
    // On Android/TV, arrow keys are used for D-pad focus navigation.
    // Channel switching uses dedicated channelUp/channelDown keys.
    final isAndroid = Platform.isAndroid;

    // Open debug info dialog with 'D' key
    if (!isAndroid && event.logicalKey == LogicalKeyboardKey.keyD) {
      if (_previewChannel != null) {
        final ps = ref.read(playerServiceProvider);
        final alts = _getFailoverAlts(_previewChannel!);
        ChannelDebugDialog.show(
          context,
          _previewChannel!,
          ps,
          mappedEpgId: _getEpgId(_previewChannel!),
          originalName: _previewChannel!.tvgName ?? _previewChannel!.name,
          currentProviderName: ref
              .read(streamAlternativesProvider)
              .providerName(_previewChannel!.providerId),
          alternatives: alts,
        );
      }
      return KeyEventResult.handled;
    }

    if (event.logicalKey == LogicalKeyboardKey.channelUp ||
        (!isAndroid && event.logicalKey == LogicalKeyboardKey.arrowUp)) {
      final newIndex = (_selectedIndex - 1).clamp(
        0,
        _filteredChannels.length - 1,
      );
      if (newIndex != _selectedIndex) {
        _selectChannel(newIndex);
        _scrollToIndex(newIndex);
      }
      return KeyEventResult.handled;
    }

    if (event.logicalKey == LogicalKeyboardKey.channelDown ||
        (!isAndroid && event.logicalKey == LogicalKeyboardKey.arrowDown)) {
      final newIndex = (_selectedIndex + 1).clamp(
        0,
        _filteredChannels.length - 1,
      );
      if (newIndex != _selectedIndex) {
        _selectChannel(newIndex);
        _scrollToIndex(newIndex);
      }
      return KeyEventResult.handled;
    }

    if (event.logicalKey == LogicalKeyboardKey.enter ||
        event.logicalKey == LogicalKeyboardKey.select) {
      if (_previewChannel != null) {
        _goFullscreen(_previewChannel!);
      }
      return KeyEventResult.handled;
    }

    if (!isAndroid && event.logicalKey == LogicalKeyboardKey.arrowLeft) {
      _adjustVolume(-5);
      return KeyEventResult.handled;
    }

    if (!isAndroid && event.logicalKey == LogicalKeyboardKey.arrowRight) {
      _adjustVolume(5);
      return KeyEventResult.handled;
    }

    // Backspace → go back in channel history
    if (event.logicalKey == LogicalKeyboardKey.backspace) {
      _goBackChannel();
      return KeyEventResult.handled;
    }

    return KeyEventResult.ignored;
  }

  void _scrollToIndex(int index) {
    // Approximate item height of ~52px
    final offset = (index * 52.0).clamp(
      0.0,
      _channelListController.position.maxScrollExtent,
    );
    _channelListController.animateTo(
      offset,
      duration: const Duration(milliseconds: 200),
      curve: Curves.easeOut,
    );
  }

  void _bindVolumePlayer(Player player) {
    _syncActiveChannelAfterPlayerReturn();
    _volumeSubscription?.cancel();
    _playingSubscription?.cancel();
    _playingSubscription = player.stream.playing.listen((_) {
      if (mounted &&
          useMobileChannelHome(
            platform: defaultTargetPlatform,
            size: MediaQuery.sizeOf(context),
            television: PlatformInfo.isTV,
          )) {
        setState(() {});
      }
    });
    _volume = player.state.volume.clamp(0.0, 100.0);
    if (_volume > 0) _preMuteVolume = _volume;
    _volumeSubscription = player.stream.volume.listen((value) {
      if (!mounted) return;
      final volume = value.clamp(0.0, 100.0);
      if ((_volume - volume).abs() < 0.01) return;
      setState(() {
        _volume = volume;
        if (volume > 0) _preMuteVolume = volume;
      });
    });
  }

  void _setPreviewVolume(double value) {
    final volume = value.clamp(0.0, 100.0);
    setState(() {
      _volume = volume;
      if (volume > 0) _preMuteVolume = volume;
    });
    unawaited(ref.read(playerServiceProvider).setVolume(volume));
  }

  Widget _buildPreviewVolumeControl() {
    return Container(
      padding: const EdgeInsets.only(left: 3, right: 10),
      decoration: BoxDecoration(
        color: const Color(0xD90B1220),
        borderRadius: BorderRadius.circular(22),
        border: Border.all(color: Colors.white24),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          IconButton(
            tooltip: _volume == 0
                ? AppMessages.text(context, "取消静音")
                : AppMessages.text(context, "静音"),
            visualDensity: VisualDensity.compact,
            icon: Icon(
              _volume == 0
                  ? Icons.volume_off_rounded
                  : _volume < 50
                  ? Icons.volume_down_rounded
                  : Icons.volume_up_rounded,
              color: Colors.white,
              size: 19,
            ),
            onPressed: () =>
                _setPreviewVolume(_volume == 0 ? _preMuteVolume : 0),
          ),
          SizedBox(
            width: 92,
            child: Slider(
              value: _volume,
              min: 0,
              max: 100,
              onChanged: _setPreviewVolume,
            ),
          ),
          Text(
            '${_volume.round()}%',
            style: const TextStyle(color: Colors.white70, fontSize: 11),
          ),
        ],
      ),
    );
  }

  void _adjustVolume(double delta) {
    setState(() {
      _showVolumeOverlay = true;
    });
    _setPreviewVolume(_volume + delta);
    _volumeOverlayTimer?.cancel();
    _volumeOverlayTimer = Timer(const Duration(milliseconds: 1500), () {
      if (mounted) setState(() => _showVolumeOverlay = false);
    });
  }

  // ---------------------------------------------------------------------------
  // Build
  // ---------------------------------------------------------------------------

  @override
  Widget build(BuildContext context) {
    if (!_initialCategoryReady) {
      return ChannelStartupProgress(status: _localizedLoadStatus(context));
    }
    if (_allChannels.isEmpty &&
        _providers.isEmpty &&
        _selectedGroup != 'Favorites' &&
        !_selectedGroup.startsWith('fav:')) {
      return _buildEmptyState(context);
    }
    if (useMobileChannelHome(
      platform: Theme.of(context).platform,
      size: MediaQuery.sizeOf(context),
      television: PlatformInfo.isTV,
    )) {
      return _buildMobileHome();
    }
    if (TabletPresentation.useSimpleHome(
      simpleMode: _simpleMode,
      television: PlatformInfo.isTV,
    )) {
      return _buildSimpleHome(context);
    }

    return PopScope(
      canPop: false,
      child: FocusTraversalGroup(
        policy: ReadingOrderTraversalPolicy(),
        child: Focus(
          focusNode: _focusNode,
          autofocus: !Platform.isAndroid,
          skipTraversal: Platform.isAndroid,
          onKeyEvent: (node, event) {
            if (event is! KeyDownEvent) return KeyEventResult.ignored;
            if (_searchFocusNode.hasFocus) return KeyEventResult.ignored;
            // Don't swallow keys when a dialog/overlay is open
            if (ModalRoute.of(context)?.isCurrent != true)
              return KeyEventResult.ignored;
            final key = event.logicalKey;
            // Let Flutter's spatial focus system handle D-pad arrows
            if (key == LogicalKeyboardKey.arrowUp ||
                key == LogicalKeyboardKey.arrowDown ||
                key == LogicalKeyboardKey.arrowLeft ||
                key == LogicalKeyboardKey.arrowRight) {
              return KeyEventResult.ignored;
            }
            return _handleKeyEvent(event);
          },
          child: Scaffold(
            backgroundColor: BobTvPalette.panel,
            body: SafeArea(
              child: Column(
                children: [
                  if (PlatformInfo.isTV)
                    const Align(
                      alignment: Alignment.centerRight,
                      child: AccountButton(),
                    )
                  else
                    _buildTopBar(context),
                  const EpgSyncNotice(),
                  Expanded(
                    child: Row(
                      children: [
                        // Collapsible sidebar tree
                        _buildSidebar(),
                        // Main content area
                        Expanded(
                          child: Column(
                            children: [
                              _buildPreviewRow(),
                              Expanded(
                                child: Stack(
                                  children: [
                                    _showGuideView
                                        ? _buildGuideView()
                                        : _buildChannelList(),
                                    if (_multiSelectMode)
                                      Positioned(
                                        left: 8,
                                        right: 8,
                                        bottom: 8,
                                        child: _buildMultiSelectBar(),
                                      ),
                                    if (!Platform.isAndroid)
                                      Positioned(
                                        right: 16,
                                        bottom: 16,
                                        child: AlternativePreviewOverlay(
                                          service: ref.read(
                                            playerServiceProvider,
                                          ),
                                        ),
                                      ),
                                  ],
                                ),
                              ),
                            ],
                          ),
                        ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Future<void> _selectMobileCategory(String group, String country) async {
    if (_categoryLoadError == null &&
        group == _selectedGroup &&
        (group != '国际' || country == _selectedInternationalCountry)) {
      return;
    }
    setState(() {
      _selectedGroup = group;
      if (country.isNotEmpty) {
        _selectedInternationalCountry = country;
      }
      _pendingAutoplayGroup = null;
      _selectedIndex = -1;
      _clearSearch();
    });
    await _loadGroupChannels(group);
    if (!mounted || group != _selectedGroup) return;
    if (_categoryLoadError != null) {
      throw StateError('Category load failed');
    }
    await _loadEpgData(
      ref.read(databaseProvider),
      _allChannels,
      _favoritedChannelIds,
    );
    await _saveSession();
  }

  Widget _buildMobileHome() {
    final service = ref.read(playerServiceProvider);
    return Scaffold(
      backgroundColor: BobTvPalette.deep,
      resizeToAvoidBottomInset: false,
      body: SafeArea(
        child: Column(
          children: [
            const EpgSyncNotice(),
            Expanded(
              child: MobileChannelHome(
                onShown: (id) {
                  final index = ChannelListIdentity.indexOf(
                    _filteredChannels,
                    id,
                    (channel) => channel.id,
                  );
                  if (index >= 0) _needProgrammes(_filteredChannels[index]);
                },
                video: _previewChannel == null
                    ? const Center(
                        child: Icon(Icons.tv, size: 64, color: Colors.white24),
                      )
                    : _buildActiveVideo(),
                channels: [
                  for (final channel in _filteredChannels)
                    MobileChannelItem(
                      id: channel.id,
                      name: _channelDisplayName(channel),
                      sourceId: channel.providerId,
                      programme: _getChannelNowPlaying(channel),
                      hasProgrammeGuide: _hasProgrammeGuide(channel),
                      logoUrl: channel.tvgLogo,
                      favorite: _favoritedChannelIds.contains(channel.id),
                    ),
                ],
                sources: {
                  for (final provider in _providers) provider.id: provider.name,
                },
                categories: _groups.isEmpty ? [_selectedGroup] : _groups,
                category: _selectedGroup,
                countries: _internationalCountries,
                country: _selectedGroup == '国际' ? _selectedInternationalCountry : '',
                currentId: _previewChannel?.id,
                currentName: _previewChannel == null
                    ? null
                    : _channelDisplayName(_previewChannel!),
                programme: _previewChannel == null
                    ? null
                    : _shownNowPlaying(_previewChannel!),
                loading: _categoryLoading,
                muted: _volume == 0,
                playing: service.player.state.playing,
                onCategory: _selectMobileCategory,
                onSelect: (id) async {
                  final index = _filteredChannels.indexWhere(
                    (channel) => channel.id == id,
                  );
                  if (index < 0) return false;
                  final selectedChannel = _filteredChannels[index];
                  await _selectChannel(index, direct: true);
                  final generation = _channelSelectionGeneration;
                  if (!mounted || service.currentChannelId != id) return false;
                  try {
                    // The view must mount before waiting for its native texture.
                    await WidgetsBinding.instance.endOfFrame;
                    if (!_allowsAudioOnly(selectedChannel)) {
                      await (service.activeVideoController.value ??
                              service.videoController)
                          .waitUntilFirstFrameRendered
                          .timeout(const Duration(seconds: 30));
                    }
                  } catch (_) {
                    return false;
                  }
                  return mounted &&
                      generation == _channelSelectionGeneration &&
                      service.currentChannelId == id &&
                      service.currentUrl != null &&
                      service.player.state.playing;
                },
                onPause: () async {
                  if (service.player.state.playing) {
                    await service.pause();
                  } else {
                    await service.player.play();
                  }
                  if (mounted) setState(() {});
                },
                onMute: () => _setPreviewVolume(_volume == 0 ? _preMuteVolume : 0),
                recentIds: _mobileRecentIds,
                onRecentChanged: (ids) {
                  _mobileRecentIds = ids;
                  unawaited(
                    SharedPreferences.getInstance().then((prefs) async {
                      await prefs.setStringList('mobile_recent_channel_ids', ids);
                    }),
                  );
                },
                onMore: () => unawaited(_showMobileTools()),
                subtitleControl:
                    _previewChannel == null || _allowsAudioOnly(_previewChannel!)
                    ? null
                    : _buildPreviewSubtitleButton(),
                details: _buildMobileDetails(),
                onChannelFavorite: (id) async {
                  final channel = _filteredChannels
                      .where((c) => c.id == id)
                      .firstOrNull;
                  if (channel != null) await _handleRouteMenuFavorite(channel);
                },
                onChannelActions: (id) async {
                  final channel = _filteredChannels
                      .where((c) => c.id == id)
                      .firstOrNull;
                  if (channel != null) await _showMobileChannelActions(channel);
                },
                onManageSources: () => context.push('/providers'),
              ),
            ),
          ],
        ),
      ),
    );
  }

  void _syncActiveChannelAfterPlayerReturn() {
    if (!mounted || _playerRouteOpen) return;
    final id = ref.read(playerServiceProvider).currentChannelId;
    if (id == null || _previewChannel?.id == id) return;
    final channel = _allChannels.where((c) => c.id == id).firstOrNull;
    if (channel == null) return;
    setState(() {
      _previewChannel = channel;
      _selectedIndex = _filteredChannels.indexWhere((c) => c.id == id);
    });
    unawaited(
      _inlineProgrammePreview.select(
        channelId: channel.id,
        epgChannelId: _getEpgId(channel),
        timeshiftHours: _epgTimeshifts[channel.id] ?? 0,
      ),
    );
    if (PlatformInfo.isMobile) {
      _mobileRecentIds = [
        id,
        ..._mobileRecentIds.where((item) => item != id),
      ].take(50).toList();
      unawaited(
        SharedPreferences.getInstance().then(
          (prefs) => prefs.setStringList(
            'mobile_recent_channel_ids',
            _mobileRecentIds,
          ),
        ),
      );
    }
    unawaited(_saveSession());
  }

  Widget _buildMobileDetails() {
    final channel = _previewChannel;
    if (channel == null) return const SizedBox.shrink();
    Widget action(String key, String label, IconData icon, VoidCallback run) =>
        OutlinedButton.icon(
          key: ValueKey(key),
          onPressed: run,
          style: OutlinedButton.styleFrom(minimumSize: const Size(48, 48)),
          icon: Icon(icon, size: 20),
          label: Text(AppMessages.text(context, label)),
        );
    final favorite = _favoritedChannelIds.contains(channel.id);
    final guide = _inlineProgrammePreview.selectedChannelId == channel.id
        ? _inlineProgrammePreview.programmes
        : const <db.EpgProgramme>[];
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: [
            action(
              'mobile-fullscreen',
              '全屏播放',
              Icons.fullscreen,
              () => _goFullscreen(channel),
            ),
            action(
              'mobile-current-favorite',
              favorite ? '取消收藏' : '加入收藏',
              favorite ? Icons.star : Icons.star_border,
              () => _handleRouteMenuFavorite(channel),
            ),
            action(
              'mobile-programmes',
              '节目单',
              Icons.schedule,
              () => _showMobileProgrammes(channel),
            ),
            action(
              'mobile-channel-actions',
              '频道操作',
              Icons.tune,
              () => _showMobileChannelActions(channel),
            ),
          ],
        ),
        if (guide.isNotEmpty) ...[
          const SizedBox(height: 16),
          for (final programme in guide.take(3))
            ListTile(
              contentPadding: EdgeInsets.zero,
              dense: true,
              title: Text(
                programme.title,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
              ),
              subtitle: Text(_mobileProgrammeTime(programme, channel)),
              onTap: () => _showMobileProgrammes(channel),
            ),
        ],
      ],
    );
  }

  Future<void> _showMobileTools() => showTouchActionSheet(
    context,
    title: AppMessages.text(context, '更多'),
    actions: [
      if (_previewChannel case final channel?)
        ..._mobileChannelActions(channel),
      TouchAction(
        'favorite-lists',
        '管理收藏夹',
        Icons.folder_special,
        _showManageFavoritesDialog,
      ),
      TouchAction('sources', '管理播放源', Icons.playlist_add, () async {
        await context.push('/providers');
      }),
      TouchAction(
        'refresh-routes',
        '重新读取线路检查结果',
        Icons.refresh,
        _routeAvailabilityLoading
            ? null
            : () async {
                setState(() => _routeAvailabilityLoading = true);
                await _refreshRouteAvailability(
                  _allChannels,
                  _categoryLoadGeneration,
                );
              },
      ),
      TouchAction('language', '语言', Icons.language, _showMobileLanguages),
      TouchAction('settings', '设置', Icons.settings, () async {
        await context.push('/settings');
      }),
    ],
  );

  List<TouchAction> _mobileChannelActions(db.Channel channel) {
    final favorite = _favoritedChannelIds.contains(channel.id);
    final size = MediaQuery.sizeOf(context);
    return [
      TouchAction(
        'fullscreen',
        '全屏播放',
        Icons.fullscreen,
        () => _goFullscreen(channel),
      ),
      TouchAction(
        'favorite',
        favorite ? '取消收藏' : '加入收藏',
        favorite ? Icons.star : Icons.star_border,
        _favoriteActionsPending.contains(channel.id)
            ? null
            : () => _handleRouteMenuFavorite(channel),
        selected: favorite,
      ),
      TouchAction(
        'channel-favorite-lists',
        '管理收藏夹',
        Icons.folder_open,
        () => _showFavoriteListSheet(channel),
      ),
      TouchAction(
        'programmes',
        '节目单',
        Icons.schedule,
        () => _showMobileProgrammes(channel),
      ),
      if (ref.read(playerServiceProvider).currentChannelId == channel.id)
        TouchAction(
          'capture',
          '截图',
          Icons.camera_alt,
          () => capturePlaybackFrame(context, ref.read(playerServiceProvider)),
        ),
      TouchAction(
        'routes',
        '线路管理',
        Icons.route,
        () => _showCardRouteMenu(
          channel,
          Offset(size.width / 2, size.height / 3),
        ),
      ),
      TouchAction(
        'category',
        '变更分类',
        Icons.category,
        () => _changeChannelCategory(channel),
      ),
    ];
  }

  Future<void> _showMobileChannelActions(db.Channel channel) =>
      showTouchActionSheet(
        context,
        title: _channelDisplayName(channel),
        actions: _mobileChannelActions(channel),
      );

  Future<void> _showMobileLanguages() {
    final scope = LanguageScope.of(context);
    return showTouchActionSheet(
      context,
      title: AppMessages.text(context, '语言'),
      actions: [
        TouchAction(
          'language-system',
          '跟随系统',
          Icons.language,
          () => scope?.onSelected('system'),
          selected: scope?.selected == null,
        ),
        for (final language in AppLanguage.values)
          TouchAction(
            'language-${language.tag}',
            language.label,
            Icons.translate,
            () => scope?.onSelected(language.tag),
            selected: scope?.selected == language,
          ),
      ],
    );
  }

  String _mobileProgrammeTime(db.EpgProgramme programme, db.Channel channel) {
    final shift = Duration(hours: _epgTimeshifts[channel.id] ?? 0);
    final localizations = MaterialLocalizations.of(context);
    String time(DateTime value) =>
        localizations.formatTimeOfDay(TimeOfDay.fromDateTime(value.add(shift)));
    return '${time(programme.start)}  ~  ${time(programme.stop)}';
  }

  Future<List<db.EpgProgramme>> _mobileProgrammes(db.Channel channel) async {
    final database = ref.read(databaseProvider);
    final service = ref.read(playerServiceProvider);
    final epgId = await resolveLiveEpgId(
      database,
      channelId: channel.id,
      providerId: channel.providerId,
      actualStreamUrl: service.currentChannelId == channel.id
          ? service.currentUrl
          : null,
      fallbackId: _getEpgId(channel),
    );
    if (epgId == null) return [];
    await database.programmeLoader?.ensure(epgId);
    return database.getUpcomingProgrammes(
      epgChannelId: epgId,
      at: DateTime.now().subtract(
        Duration(hours: _epgTimeshifts[channel.id] ?? 0),
      ),
      limit: 20,
    );
  }

  Future<void> _showMobileProgrammes(db.Channel channel) async {
    var future = _mobileProgrammes(channel);
    await showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      showDragHandle: true,
      builder: (sheetContext) => SafeArea(
        child: SizedBox(
          height: MediaQuery.sizeOf(context).height * .72,
          child: StatefulBuilder(
            builder: (context, update) => Column(
              children: [
                Padding(
                  padding: const EdgeInsets.all(16),
                  child: Text(
                    '${_channelDisplayName(channel)} · ${AppMessages.text(context, '节目单')}',
                    style: Theme.of(context).textTheme.titleLarge,
                  ),
                ),
                Expanded(
                  child: FutureBuilder<List<db.EpgProgramme>>(
                    future: future,
                    builder: (context, snapshot) {
                      if (snapshot.connectionState != ConnectionState.done)
                        return const Center(child: CircularProgressIndicator());
                      if (snapshot.hasError)
                        return Center(
                          child: TextButton.icon(
                            onPressed: () => update(
                              () => future = _mobileProgrammes(channel),
                            ),
                            icon: const Icon(Icons.refresh),
                            label: Text(AppMessages.text(context, '加载失败，请重试')),
                          ),
                        );
                      final programmes = snapshot.data ?? [];
                      if (programmes.isEmpty)
                        return Center(
                          child: Text(AppMessages.text(context, '暂无节目单')),
                        );
                      return ListView(
                        children: [
                          for (final programme in programmes)
                            ListTile(
                              title: Text(programme.title),
                              subtitle: Text(
                                _mobileProgrammeTime(programme, channel),
                              ),
                            ),
                        ],
                      );
                    },
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildUpdateBadge() {
    return DesktopUpdateBadge(
      state: DesktopUpdateService.instance.state,
      showPostExitProgress: Platform.isWindows || Platform.isMacOS,
      onInstall: (Platform.isAndroid || Platform.isWindows || Platform.isMacOS)
          ? () => unawaited(DesktopUpdateService.instance.installReady())
          : null,
      onRetry: () => unawaited(DesktopUpdateService.instance.checkNow()),
    );
  }

  Widget _buildSimpleHome(BuildContext context) {
    return ResponsiveHomeLayout(
      builder: (context, tiny) => PopScope(
        canPop: false,
        child: Scaffold(
          backgroundColor: BobTvPalette.deep,
          resizeToAvoidBottomInset: false,
          body: DecoratedBox(
            decoration: const BoxDecoration(
              gradient: LinearGradient(
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
                colors: BobTvPalette.pageGradient,
                stops: [0, 0.48, 1],
              ),
            ),
            child: SafeArea(
              child: Column(
                children: [
                  Padding(
                    padding: const EdgeInsets.fromLTRB(12, 4, 12, 4),
                    child: AdaptiveHomeToolbar(
                      compact: true,
                      brand: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: [
                          Container(
                            width: 26,
                            height: 26,
                            decoration: BoxDecoration(
                              gradient: BobTvPalette.brandGradient,
                              borderRadius: BorderRadius.circular(10),
                            ),
                            child: const Icon(
                              Icons.play_arrow_rounded,
                              color: BobTvPalette.onAccent,
                              size: 27,
                            ),
                          ),
                          const SizedBox(width: 11),
                          const Column(
                            mainAxisSize: MainAxisSize.min,
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Text(
                                'BobTV',
                                style: TextStyle(
                                  color: Colors.white,
                                  fontSize: 19,
                                  fontWeight: FontWeight.w700,
                                  letterSpacing: -0.7,
                                ),
                              ),
                              Text(
                                bobTvDisplayVersion,
                                key: ValueKey('home-version'),
                                style: TextStyle(
                                  color: Colors.white60,
                                  fontSize: 10,
                                ),
                              ),
                            ],
                          ),
                          const SizedBox(width: 16),
                          Container(
                            padding: const EdgeInsets.symmetric(
                              horizontal: 9,
                              vertical: 4,
                            ),
                            decoration: BoxDecoration(
                              color: Colors.white.withValues(alpha: 0.09),
                              borderRadius: BorderRadius.circular(6),
                            ),
                            child: Text(
                              AppMessages.text(context, "直播"),
                              style: TextStyle(
                                color: Colors.white70,
                                fontSize: 10,
                                fontWeight: FontWeight.w700,
                                letterSpacing: 1.5,
                              ),
                            ),
                          ),
                        ],
                      ),
                      actions: [
                        if (Platform.isIOS || Platform.isAndroid)
                          IconButton(
                            key: const ValueKey('tablet-more-actions'),
                            tooltip: AppMessages.text(context, '更多'),
                            icon: const Icon(Icons.more_horiz),
                            onPressed: () => _showMobileTools(),
                          ),
                        const AccountButton(),
                        const LanguageMenu(),
                        _buildUpdateBadge(),
                        const DesktopExitButton(),
                        if (!Platform.isIOS && !Platform.isAndroid)
                          PopupMenuButton<String>(
                            iconSize: tiny ? 20 : 24,
                            style: tiny
                                ? IconButton.styleFrom(
                                    minimumSize: const Size(40, 40),
                                    maximumSize: const Size(40, 40),
                                    padding: const EdgeInsets.all(4),
                                    tapTargetSize:
                                        MaterialTapTargetSize.shrinkWrap,
                                  )
                                : null,
                            tooltip: AppMessages.text(context, "更多操作"),
                            icon: const Icon(
                              Icons.more_horiz,
                              color: Colors.white70,
                            ),
                            onSelected: (action) {
                              if (action == 'refresh' &&
                                  !_routeAvailabilityLoading) {
                                setState(
                                  () => _routeAvailabilityLoading = true,
                                );
                                unawaited(
                                  _refreshRouteAvailability(
                                    _allChannels,
                                    _categoryLoadGeneration,
                                  ),
                                );
                              }
                            },
                            itemBuilder: (_) => [
                              PopupMenuItem(
                                value: 'refresh',
                                enabled: !_routeAvailabilityLoading,
                                child: Text(
                                  AppMessages.text(context, "重新读取线路检查结果"),
                                ),
                              ),
                            ],
                          ),
                      ],
                    ),
                  ),
                  const EpgSyncNotice(),
                  Expanded(
                    child: SimpleHomeContent(
                      preview: RepaintBoundary(child: _buildSimplePreview()),
                      channels: RepaintBoundary(
                        child: _buildSimpleChannelPanel(tiny: tiny),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  BoxDecoration _simpleSurfaceDecoration() => BoxDecoration(
    gradient: const LinearGradient(
      begin: Alignment.topLeft,
      end: Alignment.bottomRight,
      colors: BobTvPalette.panelGradient,
      stops: [0, 0.5, 1],
    ),
    borderRadius: BorderRadius.circular(28),
    border: Border.all(color: BobTvPalette.outline.withValues(alpha: 0.42)),
    boxShadow: const [
      BoxShadow(
        color: Color(0x50000000),
        blurRadius: 30,
        offset: Offset(0, 14),
      ),
    ],
  );

  Widget _buildSimplePreview() {
    final channel = _previewChannel;
    final nowPlaying = channel == null ? null : _shownNowPlaying(channel);
    return Container(
      decoration: _simpleSurfaceDecoration(),
      padding: const EdgeInsets.all(8),
      child: Column(
        children: [
          Expanded(
            child: ClipRRect(
              borderRadius: BorderRadius.circular(20),
              child: Stack(
                fit: StackFit.expand,
                children: [
                  ColoredBox(
                    color: Colors.black,
                    child: channel == null
                        ? const Center(
                            child: Icon(
                              Icons.tv_rounded,
                              color: Colors.white24,
                              size: 76,
                            ),
                          )
                        : GestureDetector(
                            onDoubleTap: () => _goFullscreen(channel),
                            onSecondaryTapUp: (details) =>
                                _showCurrentRouteMenu(details.globalPosition),
                            onLongPressStart: (details) =>
                                _showCurrentRouteMenu(details.globalPosition),
                            child: _buildActiveVideo(),
                          ),
                  ),
                  if (channel != null)
                    Positioned(
                      left: 12,
                      bottom: 12,
                      child: _buildPreviewVolumeControl(),
                    ),
                  if (channel != null)
                    Positioned(
                      right: 12,
                      bottom: 12,
                      child: AlternativePreviewOverlay(
                        service: ref.read(playerServiceProvider),
                      ),
                    ),
                ],
              ),
            ),
          ),
          const SizedBox(height: 8),
          ValueListenableBuilder<RouteSearchProgress?>(
            valueListenable: ref
                .read(playerServiceProvider)
                .routeSearchProgress,
            builder: (context, progress, _) {
              if (progress == null) return const SizedBox.shrink();
              return Padding(
                padding: const EdgeInsets.only(bottom: 12),
                child: Row(
                  children: [
                    if (progress.active)
                      const SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(strokeWidth: 2),
                      ),
                    if (progress.active) const SizedBox(width: 9),
                    Expanded(
                      child: Text(
                        progress.total > 0
                            ? '${AppMessages.text(context, progress.stage)} ${progress.index}/${progress.total}  ${progress.label}'
                            : AppMessages.text(context, progress.stage),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          color: BobTvPalette.accent,
                          fontSize: 12,
                        ),
                      ),
                    ),
                  ],
                ),
              );
            },
          ),
          Row(
            children: [
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(
                      AppMessages.text(context, "正在播放"),
                      style: const TextStyle(
                        color: BobTvPalette.accent,
                        fontSize: 12,
                        fontWeight: FontWeight.w700,
                        letterSpacing: 1.1,
                      ),
                    ),
                    const SizedBox(height: 4),
                    Text(
                      channel == null
                          ? AppMessages.text(context, "欢迎使用 BobTV")
                          : _channelDisplayName(channel),
                      maxLines: 1,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        color: Colors.white,
                        fontSize: 18,
                        fontWeight: FontWeight.w700,
                        letterSpacing: -0.5,
                      ),
                    ),
                    if (nowPlaying != null)
                      Text(
                        nowPlaying,
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(color: Colors.white60),
                      ),
                    if (channel != null)
                      Text(
                        playingRouteCountLabel(
                          ref.read(playerServiceProvider).currentCandidateCount,
                          context: context,
                        ),
                        maxLines: 1,
                        overflow: TextOverflow.ellipsis,
                        style: const TextStyle(
                          color: Colors.white60,
                          fontSize: 10,
                        ),
                      ),
                  ],
                ),
              ),
              if (channel != null) ...[
                if (!_allowsAudioOnly(channel)) _buildPreviewSubtitleButton(),
                IconButton(
                  tooltip: _favoritedChannelIds.contains(channel.id)
                      ? AppMessages.text(context, "取消收藏")
                      : AppMessages.text(context, "加入收藏"),
                  onPressed: _favoriteActionsPending.contains(channel.id)
                      ? null
                      : () => _handleRouteMenuFavorite(channel),
                  icon: Icon(
                    _favoritedChannelIds.contains(channel.id)
                        ? Icons.star_rounded
                        : Icons.star_border_rounded,
                    color: Colors.amber,
                  ),
                ),
                PlayerPresentationButtons(
                  showWindowPin: PlatformInfo.isDesktop,
                  onWindowPlayback: PlatformInfo.isDesktop
                      ? () => _openPlayer(channel, startFullscreen: false)
                      : null,
                  onFullscreen: () => _goFullscreen(channel),
                ),
              ],
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildPreviewSubtitleButton() => SubtitleMenuButton(
    session: () {
      final service = ref.read(playerServiceProvider);
      final player =
          service.activeVideoController.value?.player ?? service.player;
      return player is ManagedPlayer ? player.liveSubtitles : null;
    },
  );

  Widget _buildActiveVideo() {
    final service = ref.read(playerServiceProvider);
    final initialController = service.videoController;
    return ValueListenableBuilder<VideoController?>(
      valueListenable: service.activeVideoController,
      builder: (context, controller, _) {
        final channel = _previewChannel;
        final active = controller ?? initialController;
        if (channel != null && _allowsAudioOnly(channel)) {
          return RadioPlaybackSurface.forPlayer(
            key: ValueKey(active.player),
            player: active.player,
            channelName: _channelDisplayName(channel),
            logoUrl: channel.tvgLogo,
          );
        }
        return RepaintBoundary(
          child: BobtvVideo(
            key: ValueKey(controller ?? initialController),
            controller: controller ?? initialController,
            channelName: channel == null ? null : _channelDisplayName(channel),
            controls: NoVideoControls,
            fit: TabletPresentation.videoFit,
          ),
        );
      },
    );
  }

  String? _compactChinaSection;

  Widget _buildCompactCategories({required bool tiny}) {
    final favorites =
        _selectedGroup == 'Favorites' || _selectedGroup.startsWith('fav:');
    final international = _selectedGroup == '国际';
    final other = _selectedGroup == '其他';
    final mainland = !favorites && !international && !other;
    final province = ChannelCategoryClassifier.provinceCategories.contains(
      _selectedGroup.split(' / ').first,
    );
    final section =
        _compactChinaSection ??
        (province ? '地方台' : _selectedGroup.split(' / ').first);
    final customGroups = _groups
        .where((g) => !ChannelCategoryClassifier.categories.contains(g))
        .toList();
    final customRoots = customGroups
        .map((g) => g.split(' / ').first)
        .where((g) => !ChannelCategoryClassifier.categories.contains(g))
        .toSet()
        .toList();
    final levels = <Widget>[
      CompactCategoryRow(
        tiny: tiny,
        level: 1,
        title: AppMessages.text(context, "主分类"),
        options: [
          CompactCategoryOption(
            id: 'favorites',
            label: AppMessages.text(context, "我的收藏"),
            selected: favorites,
            onTap: () => _selectGroupAndPlayFirst('Favorites'),
          ),
          CompactCategoryOption(
            id: 'china',
            label: AppMessages.text(context, "中国"),
            selected: mainland,
            onTap: () {
              setState(() => _compactChinaSection = null);
              if (!mainland) _selectGroupAndPlayFirst('央视');
            },
          ),
          CompactCategoryOption(
            id: 'international',
            label: AppMessages.text(context, "国际"),
            selected:
                international &&
                !_pinnedInternationalCountries.contains(
                  _selectedInternationalCountry,
                ),
            onTap: () => _selectGroupAndPlayFirst('国际'),
          ),
          CompactCategoryOption(
            id: 'other',
            label: AppMessages.text(context, "其他"),
            selected: other,
            onTap: () => _selectGroupAndPlayFirst('其他'),
          ),
          for (final country in _pinnedInternationalCountries)
            CompactCategoryOption(
              id: country,
              label: AppMessages.category(context, country),
              selected:
                  international && _selectedInternationalCountry == country,
              onTap: () => _selectPinnedCountry(country),
              onContextMenu: (p) => _showCountryPinMenu(country, p),
            ),
        ],
      ),
    ];
    if (mainland) {
      levels.add(
        CompactCategoryRow(
          tiny: tiny,
          level: 2,
          title: AppMessages.text(context, "频道分类"),
          options: [
            for (final group in ['央视', '数字', '广播', '地方台', ...customRoots])
              CompactCategoryOption(
                id: group,
                label: AppMessages.category(context, group),
                selected: section == group,
                onTap: () {
                  setState(() => _compactChinaSection = group);
                  if (group == '地方台') {
                    return;
                  }
                  final destination = _groups.contains(group)
                      ? group
                      : customGroups.firstWhere(
                          (g) => g.startsWith('$group / '),
                          orElse: () => group,
                        );
                  _selectGroupAndPlayFirst(destination);
                },
              ),
          ],
        ),
      );
      if (section == '地方台') {
        final provinces = ChannelCategoryClassifier.provinceCategories;
        levels.add(
          CompactCategoryRow(
            tiny: tiny,
            level: 3,
            title: AppMessages.text(context, "地区"),
            options: [
              for (final group in provinces.toSet())
                CompactCategoryOption(
                  id: group,
                  label: AppMessages.category(context, group),
                  selected: _selectedGroup == group,
                  onTap: () => _selectGroupAndPlayFirst(group),
                ),
            ],
          ),
        );
      } else {
        final children = _groups
            .where((g) => g == section || g.startsWith('$section / '))
            .toList();
        if (children.any((g) => g.contains(' / '))) {
          levels.add(
            CompactCategoryRow(
              tiny: tiny,
              level: 3,
              title: AppMessages.text(context, "子分类"),
              options: [
                for (final group in children)
                  CompactCategoryOption(
                    id: group,
                    label: group == section
                        ? AppMessages.text(context, '全部')
                        : AppMessages.category(
                            context,
                            group.substring(section.length + 3),
                          ),
                    selected: _selectedGroup == group,
                    onTap: () => _selectGroupAndPlayFirst(group),
                  ),
              ],
            ),
          );
        }
      }
    } else if (international) {
      if (_internationalCountries.isNotEmpty) {
        levels.add(
          CompactCategoryRow(
            tiny: tiny,
            level: 2,
            title: AppMessages.text(context, "国家或地区"),
            countryIndex: true,
            countryLocale: AppLanguage.resolve([
              Localizations.localeOf(context),
            ], null).tag,
            options: [
              for (final country in _internationalCountries)
                CompactCategoryOption(
                  id: country,
                  label: AppMessages.category(context, country),
                  selected: country == _selectedInternationalCountry,
                  onTap: () => _selectInternationalCountry(country),
                  onContextMenu: (p) => _showCountryPinMenu(country, p),
                ),
            ],
          ),
        );
      }
      levels.add(
        CompactCategoryRow(
          tiny: tiny,
          level: 3,
          title: AppMessages.text(context, "广播或电视"),
          options: [
            for (final media in ['电视', '广播'])
              CompactCategoryOption(
                id: media,
                label: AppMessages.category(context, media),
                selected: media == _selectedInternationalMedia,
                onTap: () => _selectInternationalMedia(media),
              ),
          ],
        ),
      );
      final genres = _internationalGenresForSelectedCountry();
      if (_selectedInternationalMedia == '电视' && genres.isNotEmpty) {
        levels.add(
          CompactCategoryRow(
            tiny: tiny,
            level: 4,
            title: AppMessages.text(context, "节目类型"),
            options: [
              for (final genre in genres)
                CompactCategoryOption(
                  id: genre,
                  label: AppMessages.category(context, genre),
                  selected: genre == _selectedInternationalGenre,
                  onTap: () => _selectInternationalGenre(genre),
                ),
            ],
          ),
        );
      }
    } else if (favorites && _favoriteLists.isNotEmpty) {
      levels.add(
        CompactCategoryRow(
          tiny: tiny,
          level: 2,
          title: AppMessages.text(context, "收藏列表"),
          options: [
            CompactCategoryOption(
              id: 'all',
              label: AppMessages.text(context, "全部收藏"),
              selected: _selectedGroup == 'Favorites',
              onTap: () => _selectGroupAndPlayFirst('Favorites'),
            ),
            for (final list in _favoriteLists)
              CompactCategoryOption(
                id: list.id,
                label: list.name,
                selected: _selectedGroup == 'fav:${list.id}',
                onTap: () => _selectGroupAndPlayFirst('fav:${list.id}'),
              ),
          ],
        ),
      );
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: [
        for (var i = 0; i < levels.length; i++) ...[
          if (i > 0) const SizedBox(height: 3),
          levels[i],
        ],
      ],
    );
  }

  Widget _buildSimpleChannelPanel({required bool tiny}) {
    return Container(
      decoration: _simpleSurfaceDecoration(),
      padding: const EdgeInsets.all(8),
      child: SimpleChannelPanelFrame(
        compact: true,
        tiny: tiny,
        onSearch: () => showDialog<void>(
          context: context,
          builder: (dialogContext) => AlertDialog(
            backgroundColor: BobTvPalette.raised,
            title: Text(
              AppMessages.text(context, "搜索当前分类"),
              style: TextStyle(color: Colors.white, fontSize: 16),
            ),
            content: TextField(
              controller: _searchController,
              autofocus: true,
              style: const TextStyle(color: Colors.white),
              onChanged: (value) => setState(() {
                _searchQuery = value;
                _applyFilters();
              }),
              onSubmitted: (_) => Navigator.pop(dialogContext),
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(dialogContext),
                child: Text(AppMessages.text(context, "完成")),
              ),
            ],
          ),
        ),
        header: SimpleChannelPanelHeader(
          compact: true,
          syncBadge: SharedSyncBadge(
            catalog: ref
                .read(sourceMaintenanceCoordinatorProvider)
                .websiteCatalog
                .state,
            upload: ref
                .read(sourceMaintenanceCoordinatorProvider)
                .inventory
                .state,
          ),
          summary: _routeAvailabilityLoading
              ? AppMessages.text(context, "正在读取服务器线路状态…")
              : AppMessages.text(context, "{0} 个频道", [
                  _filteredChannels.length,
                ]),
        ),
        navigation: _buildCompactCategories(tiny: tiny),
        search: TextField(
          controller: _searchController,
          style: const TextStyle(color: Colors.white, fontSize: 12),
          decoration: InputDecoration(
            isDense: true,
            contentPadding: const EdgeInsets.symmetric(
              horizontal: 10,
              vertical: 8,
            ),
            prefixIconConstraints: const BoxConstraints(
              minWidth: 32,
              minHeight: 32,
            ),
            hintText: AppMessages.text(context, "搜索当前分类"),
            hintStyle: const TextStyle(color: Colors.white54),
            prefixIcon: const Icon(Icons.search_rounded, color: Colors.white54),
            filled: true,
            fillColor: BobTvPalette.background,
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(16),
              borderSide: const BorderSide(color: Colors.white12),
            ),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(16),
              borderSide: const BorderSide(color: Colors.white12),
            ),
          ),
          onChanged: (value) => setState(() {
            _searchQuery = value;
            _applyFilters();
          }),
        ),
        body: _filteredChannels.isEmpty
            ? Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    ChannelCatalogStatus(
                      category: _selectedGroup == '国际'
                          ? _selectedInternationalCountry
                          : _selectedGroup == 'Favorites'
                          ? '我的收藏'
                          : _selectedGroup,
                      loading: _categoryLoading,
                      checking: _routeAvailabilityLoading,
                      onRetry: () => _loadGroupChannels(_selectedGroup),
                    ),
                  ],
                ),
              )
            : LayoutBuilder(
                builder: (context, constraints) {
                  final columns = TabletPresentation.channelColumns(
                    constraints.maxWidth,
                    compact: true,
                    tiny: tiny,
                  );
                  final guideIndex = ChannelListIdentity.indexOf(
                    _filteredChannels,
                    _inlineProgrammePreview.selectedChannelId,
                    (c) => c.id,
                  );
                  final hasGuide = guideIndex >= 0;
                  final hasProgrammes =
                      _inlineProgrammePreview.programmes.isNotEmpty;
                  final singleLineGuide = constraints.maxHeight < 230;
                  final guideHeight = hasGuide
                      ? hasProgrammes
                            ? ChannelProgrammeStrip.compactHeight(
                                MediaQuery.textScalerOf(context),
                                singleLine: singleLineGuide,
                                dense: tiny,
                              )
                            : 96.0
                      : 0.0;
                  return InlineExpandedChannelGrid(
                    cardHeight: TabletPresentation.compactCardHeight(
                      constraints.maxHeight,
                      guideHeight,
                      tiny: tiny,
                    ),
                    spacing: 8,
                    guideGap: tiny ? 4 : 6,
                    padding: tiny
                        ? const EdgeInsets.fromLTRB(4, 2, 4, 4)
                        : const EdgeInsets.fromLTRB(4, 4, 4, 8),
                    channelIds: _filteredChannels.map((c) => c.id).toList(),
                    columns: columns,
                    expandedChannelId: hasGuide
                        ? _inlineProgrammePreview.selectedChannelId
                        : null,
                    expandedContent: hasGuide
                        ? Container(
                            key: _inlineProgrammeStripKey,
                            child: !hasProgrammes
                                ? ServerEpgChannelStatus(
                                    epgChannelId:
                                        _inlineProgrammePreview.epgChannelId,
                                    fallback: ChannelProgrammeStatus(
                                      loading: _inlineProgrammePreview.loading,
                                      failed: _inlineProgrammePreview.failed,
                                      hasMapping:
                                          _inlineProgrammePreview.hasMapping,
                                    ),
                                  )
                                : ChannelProgrammeStrip(
                                    key: ValueKey(
                                      'programme-strip-${_inlineProgrammePreview.selectedChannelId}',
                                    ),
                                    channelName: _channelDisplayName(
                                      _filteredChannels[guideIndex],
                                    ),
                                    embedded: true,
                                    compact: true,
                                    compactSingleLine: singleLineGuide,
                                    compactDense: tiny,
                                    showHeader: false,
                                    programmes:
                                        _inlineProgrammePreview.programmes,
                                    timeshiftHours:
                                        _inlineProgrammePreview.timeshiftHours,
                                    onProgrammeBoundary: () =>
                                        _refreshInlineProgrammeStrip(
                                          forceRefresh: true,
                                        ),
                                  ),
                          )
                        : null,
                    cardBuilder: (context, index) {
                      final channel = _filteredChannels[index];
                      final selected =
                          _selectedIndex >= 0 &&
                          ChannelListIdentity.matches(
                            _previewChannel?.id,
                            channel.id,
                          );
                      final service = ref.read(playerServiceProvider);
                      return ChannelCardPlaybackBinding(
                        key: ValueKey('channel-card-${channel.id}'),
                        channelId: channel.id,
                        selected: selected,
                        pending: ChannelListIdentity.matches(
                          _pendingChannelId,
                          channel.id,
                        ),
                        preparedChannelId: () =>
                            _preparedChannelId == channel.id
                            ? service.preparedChannelId
                            : null,
                        previewController: service.previewVideoController,
                        mainProgress: service.routeSearchProgress,
                        previewProgress: service.channelPreviewProgress,
                        builder: (previewController, progress, loading) =>
                            _buildSimpleChannelTile(
                              channel,
                              tiny: tiny,
                              joinedToProgramme:
                                  hasGuide && index == guideIndex,
                              selected: selected,
                              loading: loading,
                              loadingProgress: progress,
                              previewController: previewController,
                              onTap: () => _onSimpleChannelTap(channel),
                              onDoubleTap: () =>
                                  _selectChannelById(channel.id, force: true),
                              onContextMenu: (position) =>
                                  selected && service.currentUrl != null
                                  ? _showCurrentRouteMenu(position)
                                  : _showCardRouteMenu(channel, position),
                            ),
                      );
                    },
                  );
                },
              ),
      ),
    );
  }

  Widget _buildSimpleChannelTile(
    db.Channel channel, {
    bool tiny = false,
    required bool joinedToProgramme,
    required bool selected,
    required bool loading,
    required RouteSearchProgress? loadingProgress,
    required VideoController? previewController,
    required Future<void> Function() onTap,
    required Future<void> Function() onDoubleTap,
    ValueChanged<Offset>? onContextMenu,
  }) {
    const accents = <Color>[
      Color(0xFF6E9DDB),
      Color(0xFF987FCA),
      Color(0xFF5BAFA8),
      Color(0xFFC39072),
      Color(0xFF819ACF),
    ];
    final accent = accents[channel.name.hashCode.abs() % accents.length];
    final logoUrl = channel.tvgLogo;
    final hasLogo =
        logoUrl != null &&
        (logoUrl.startsWith('https://') || logoUrl.startsWith('http://'));
    final name = _channelDisplayName(channel);
    final radio = _allowsAudioOnly(channel);
    Widget? cardSpectrum;
    if (radio && previewController != null) {
      cardSpectrum = RadioCardSpectrum.forPlayer(previewController.player);
    } else if (radio && selected) {
      final service = ref.read(playerServiceProvider);
      cardSpectrum = ValueListenableBuilder<VideoController?>(
        valueListenable: service.activeVideoController,
        builder: (context, controller, _) => RadioCardSpectrum.forPlayer(
          (controller ?? service.videoController).player,
        ),
      );
    }
    return GestureDetector(
      onSecondaryTapUp: onContextMenu == null
          ? null
          : (details) => onContextMenu(details.globalPosition),
      child: ChannelCardFeedback(
        joinedToProgramme: joinedToProgramme,
        loading: loading,
        onTap: onTap,
        onDoubleTap: onDoubleTap,
        onContextMenu: onContextMenu,
        builder: (busy) => AnimatedScale(
          scale: selected && !joinedToProgramme ? 1.008 : 1,
          duration: const Duration(milliseconds: 180),
          curve: Curves.easeOutCubic,
          child: AnimatedContainer(
            duration: joinedToProgramme
                ? Duration.zero
                : const Duration(milliseconds: 180),
            decoration: channelCardDecoration(
              accent: accent,
              selected: selected,
              joinedToProgramme: joinedToProgramme,
            ),
            child: ClipRRect(
              borderRadius: joinedToProgramme
                  ? const BorderRadius.vertical(top: Radius.circular(19))
                  : BorderRadius.circular(19),
              child: Material(
                color: Colors.transparent,
                child: InkWell(
                  hoverColor: joinedToProgramme
                      ? Colors.transparent
                      : Colors.white.withValues(alpha: 0.12),
                  // Immediate pointer activation is handled by the feedback shell.
                  onTap: () {},
                  canRequestFocus: false,
                  excludeFromSemantics: true,
                  child: Stack(
                    fit: StackFit.expand,
                    children: [
                      if (previewController != null && !radio)
                        Positioned.fill(
                          child: IgnorePointer(
                            child: RepaintBoundary(
                              child: BobtvVideo(
                                controller: previewController,
                                controls: NoVideoControls,
                                fill: Colors.black,
                                fit: TabletPresentation.videoFit,
                              ),
                            ),
                          ),
                        )
                      else
                        Positioned.fill(
                          child: RepaintBoundary(
                            child: ImageFiltered(
                              imageFilter: ui.ImageFilter.blur(
                                sigmaX: 7,
                                sigmaY: 7,
                              ),
                              child: Opacity(
                                opacity: 0.3,
                                child: Center(
                                  child: hasLogo
                                      ? ServerImage.network(
                                          logoUrl!,
                                          width: 270,
                                          height: 160,
                                          fit: BoxFit.contain,
                                          cacheWidth: 320,
                                          errorBuilder: (_, __, ___) =>
                                              _buildSimpleChannelMonogram(name),
                                        )
                                      : _buildSimpleChannelMonogram(name),
                                ),
                              ),
                            ),
                          ),
                        ),
                      const DecoratedBox(
                        decoration: BoxDecoration(
                          gradient: LinearGradient(
                            begin: Alignment.topCenter,
                            end: Alignment.bottomCenter,
                            colors: [Color(0x15081220), Color(0xE6081220)],
                            stops: [0.12, 1],
                          ),
                        ),
                      ),
                      Padding(
                        padding: EdgeInsets.all(tiny ? 6 : 9),
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Row(
                              children: [
                                if (_hasProgrammeGuide(channel)) ...[
                                  ChannelEpgBadge(size: tiny ? 13 : 15),
                                  const SizedBox(width: 6),
                                ],
                                Expanded(
                                  child: Text(
                                    selected
                                        ? AppMessages.text(context, "● 正在播放")
                                        : previewController != null
                                        ? AppMessages.text(context, "● 静音预览")
                                        : '',
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                    style: TextStyle(
                                      color: BobTvPalette.ink,
                                      fontSize: tiny ? 8 : 9,
                                      fontWeight: FontWeight.w700,
                                    ),
                                  ),
                                ),
                                if (busy) ...[
                                  const SizedBox(
                                    width: 13,
                                    height: 13,
                                    child: CircularProgressIndicator(
                                      strokeWidth: 2,
                                      color: Colors.white,
                                    ),
                                  ),
                                  const SizedBox(width: 6),
                                ],
                                Expanded(
                                  child: Text(
                                    loading && loadingProgress != null
                                        ? AppMessages.text(
                                            context,
                                            "{0}/{1} 路",
                                            [
                                              loadingProgress.index,
                                              loadingProgress.total,
                                            ],
                                          )
                                        : AppMessages.text(context, "{0} 路候选", [
                                            _candidateRouteCount(channel),
                                          ]),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                    textAlign: TextAlign.right,
                                    style: TextStyle(
                                      color: Colors.white70,
                                      fontSize: tiny ? 8 : 9,
                                    ),
                                  ),
                                ),
                              ],
                            ),
                            if (cardSpectrum != null)
                              Expanded(child: cardSpectrum)
                            else
                              const Spacer(),
                            Text(
                              name,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(
                                color: Colors.white,
                                fontWeight: FontWeight.w800,
                                fontSize: tiny ? 13 : 16,
                                height: 1.08,
                                shadows: [
                                  Shadow(color: Colors.black87, blurRadius: 8),
                                ],
                              ),
                            ),
                            SizedBox(height: tiny ? 2 : 4),
                            Row(
                              children: [
                                Expanded(
                                  child: Text(
                                    previewController != null
                                        ? AppMessages.text(context, "点击切换到主画面")
                                        : busy
                                        ? loadingProgress == null
                                              ? AppMessages.text(
                                                  context,
                                                  "正在准备预览",
                                                )
                                              : AppMessages.text(
                                                  context,
                                                  "正在尝试线路",
                                                )
                                        : AppMessages.text(
                                            context,
                                            "单击预览 · 双击播放",
                                          ),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                    style: TextStyle(
                                      color: Colors.white70,
                                      fontSize: tiny ? 8 : 9,
                                    ),
                                  ),
                                ),
                                if (_favoritedChannelIds.contains(channel.id))
                                  const Icon(
                                    Icons.star_rounded,
                                    color: Color(0xFFFFD36B),
                                    size: 15,
                                  ),
                              ],
                            ),
                          ],
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildSimpleChannelMonogram(String name) {
    final compact = name.replaceAll(RegExp(r'\s+'), '');
    final monogram = compact.length > 4 ? compact.substring(0, 4) : compact;
    return Text(
      monogram.isEmpty ? 'TV' : monogram,
      maxLines: 1,
      style: const TextStyle(
        color: Colors.white,
        fontSize: 58,
        fontWeight: FontWeight.w800,
        letterSpacing: -1,
      ),
    );
  }

  String _localizedLoadStatus(BuildContext context) {
    return AppMessages.text(context, _loadStatus, [
      if (_loadStatusArgs.isNotEmpty)
        AppMessages.category(context, _loadStatusArgs.first as String),
      ..._loadStatusArgs.skip(1),
    ]);
  }

  Widget _buildEmptyState(BuildContext context) {
    final waitingForBundledSources =
        !UserSourcePolicy.enabled && _providers.isEmpty;
    final title = _categoryLoading
        ? AppMessages.text(context, "正在载入 {0}…", [
            AppMessages.category(context, _selectedGroup),
          ])
        : waitingForBundledSources
        ? AppMessages.text(context, "正在初始化共享频道")
        : AppMessages.text(context, "当前分类暂无频道");
    final message = _categoryLoading
        ? AppMessages.text(context, "频道和备用线路会在载入完成后自动显示")
        : waitingForBundledSources
        ? AppMessages.text(context, "BobTV 正在载入已分类的启动清单，并与网站同步")
        : AppMessages.text(
            context,
            UserSourcePolicy.enabled
                ? '空播放器添加说明'
                : "频道会自动从 BobTV 网站同步，暂时没有可用线路时可稍后重试",
          );
    return Scaffold(
      body: SafeArea(
        child: Column(
          children: [
            _buildTopBar(context),
            Expanded(
              child: Center(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: [
                    if (_categoryLoading || waitingForBundledSources)
                      const SizedBox(
                        width: 44,
                        height: 44,
                        child: CircularProgressIndicator(strokeWidth: 3),
                      )
                    else
                      const Icon(
                        Icons.live_tv_rounded,
                        size: 64,
                        color: Colors.white24,
                      ),
                    const SizedBox(height: 16),
                    Text(
                      title,
                      style: const TextStyle(
                        fontSize: 20,
                        color: Colors.white70,
                      ),
                    ),
                    const SizedBox(height: 8),
                    ValueListenableBuilder<WebsiteCatalogProgress>(
                      valueListenable: ref
                          .read(sourceMaintenanceCoordinatorProvider)
                          .websiteCatalog
                          .state,
                      builder: (context, progress, _) => Text(
                        progress.phase.isNotEmpty && !progress.complete
                            ? progress.total > 0
                                  ? '${AppMessages.text(context, progress.phase)} ${progress.imported}/${progress.total}'
                                  : AppMessages.text(context, progress.phase)
                            : message,
                        textAlign: TextAlign.center,
                        style: const TextStyle(
                          fontSize: 14,
                          color: Colors.white38,
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
            const SizedBox(height: 24),
            OutlinedButton.icon(
              autofocus: true,
              key: const ValueKey('empty-add-source'),
              onPressed: () async {
                if (UserSourcePolicy.enabled) {
                  await showAddProviderDialog(context);
                } else {
                  await ref
                      .read(sourceMaintenanceCoordinatorProvider)
                      .websiteCatalog
                      .sync();
                }
              },
              icon: Icon(UserSourcePolicy.enabled ? Icons.add : Icons.refresh),
              label: Text(
                AppMessages.text(
                  context,
                  UserSourcePolicy.enabled ? '添加电视源' : "重新同步频道",
                ),
              ),
            ),
            const Spacer(),
          ],
        ),
      ),
    );
  }

  Widget _buildTopBar(BuildContext context) {
    if (useMobileChannelHome(
      platform: defaultTargetPlatform,
      size: MediaQuery.sizeOf(context),
      television: PlatformInfo.isTV,
    )) {
      return Padding(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
        child: Row(
          children: [
            const Text('BobTV'),
            const SizedBox(width: 12),
            Expanded(
              child: Text(
                _localizedLoadStatus(context),
                maxLines: 1,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(fontSize: 11, color: Colors.white54),
              ),
            ),
            const AccountButton(),
            const LanguageMenu(),
          ],
        ),
      );
    }
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      child: Row(
        children: [
          Text(
            'BobTV',
            style: TextStyle(
              fontSize: 14,
              fontWeight: FontWeight.w500,
              color: Colors.white.withValues(alpha: 0.4),
            ),
          ),
          const SizedBox(width: 10),
          _buildUpdateBadge(),
          const AccountButton(),
          const LanguageMenu(),
          const DesktopExitButton(),
          const SizedBox(width: 10),
          ConstrainedBox(
            constraints: const BoxConstraints(maxWidth: 180),
            child: Text(
              _localizedLoadStatus(context),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(fontSize: 11, color: Colors.white30),
            ),
          ),
          const SizedBox(width: 16),
          if (_previewChannel != null) ...[
            Text(
              AppMessages.text(context, "备选 {0} 条", [
                _verifiedAlternativeCount(_previewChannel!),
              ]),
              style: const TextStyle(color: Colors.white70, fontSize: 12),
            ),
            const SizedBox(width: 12),
          ],
          Expanded(
            child: SizedBox(
              height: 36,
              child: RawAutocomplete<String>(
                textEditingController: _searchController,
                focusNode: _searchFocusNode,
                optionsBuilder: (textEditingValue) {
                  if (textEditingValue.text.isEmpty &&
                      _searchHistory.isNotEmpty) {
                    return _searchHistory;
                  }
                  if (_searchHistory.isEmpty)
                    return const Iterable<String>.empty();
                  final q = textEditingValue.text.toLowerCase();
                  return _searchHistory.where(
                    (h) => h.toLowerCase().contains(q),
                  );
                },
                fieldViewBuilder:
                    (context, controller, focusNode, onFieldSubmitted) {
                      return TextField(
                        controller: controller,
                        focusNode: focusNode,
                        style: const TextStyle(
                          color: Colors.white,
                          fontSize: 14,
                        ),
                        decoration: InputDecoration(
                          hintText: AppMessages.text(context, "搜索频道…"),
                          hintStyle: const TextStyle(color: Colors.white38),
                          filled: true,
                          fillColor: Colors.white12,
                          contentPadding: const EdgeInsets.symmetric(
                            horizontal: 12,
                          ),
                          border: OutlineInputBorder(
                            borderRadius: BorderRadius.circular(8),
                            borderSide: BorderSide.none,
                          ),
                          prefixIcon: const Icon(
                            Icons.search_rounded,
                            size: 18,
                            color: Colors.white38,
                          ),
                          suffixIcon: _searchQuery.isNotEmpty
                              ? IconButton(
                                  icon: const Icon(
                                    Icons.close,
                                    size: 18,
                                    color: Colors.white54,
                                  ),
                                  onPressed: () {
                                    setState(() {
                                      _clearSearch();
                                    });
                                    _focusNode.requestFocus();
                                  },
                                )
                              : null,
                        ),
                        onChanged: (value) {
                          _searchDebounce?.cancel();
                          _searchQuery = value;
                          _searchDebounce = Timer(
                            const Duration(seconds: 2),
                            () {
                              if (mounted) setState(() => _applyFilters());
                            },
                          );
                        },
                        onSubmitted: (value) {
                          if (value.trim().isNotEmpty)
                            _addSearchHistory(value.trim());
                          _focusNode.requestFocus();
                        },
                      );
                    },
                optionsViewBuilder: (context, onSelected, options) {
                  return Align(
                    alignment: Alignment.topLeft,
                    child: Material(
                      elevation: 8,
                      color: BobTvPalette.panel,
                      borderRadius: BorderRadius.circular(8),
                      child: ConstrainedBox(
                        constraints: const BoxConstraints(
                          maxHeight: 240,
                          maxWidth: 400,
                        ),
                        child: ListView.builder(
                          padding: const EdgeInsets.symmetric(vertical: 4),
                          shrinkWrap: true,
                          itemCount: options.length,
                          itemBuilder: (context, index) {
                            final option = options.elementAt(index);
                            return ListTile(
                              dense: true,
                              leading: const Icon(
                                Icons.history,
                                size: 16,
                                color: Colors.white38,
                              ),
                              title: Text(
                                option,
                                style: const TextStyle(
                                  color: Colors.white70,
                                  fontSize: 13,
                                ),
                              ),
                              trailing: IconButton(
                                icon: const Icon(
                                  Icons.close,
                                  size: 14,
                                  color: Colors.white24,
                                ),
                                onPressed: () {
                                  setState(() {
                                    _searchHistory.remove(option);
                                    SharedPreferences.getInstance().then((
                                      prefs,
                                    ) {
                                      prefs.setStringList(
                                        _kSearchHistory,
                                        _searchHistory,
                                      );
                                    });
                                  });
                                },
                              ),
                              onTap: () => onSelected(option),
                            );
                          },
                        ),
                      ),
                    ),
                  );
                },
                onSelected: (selection) {
                  _searchController.text = selection;
                  setState(() {
                    _searchQuery = selection;
                    _applyFilters();
                  });
                  _focusNode.requestFocus();
                },
              ),
            ),
          ),
          Flexible(
            child: SingleChildScrollView(
              scrollDirection: Axis.horizontal,
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: [
                  Tooltip(
                    message: AppMessages.text(context, "显示或隐藏没有近期验证可用线路的频道"),
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Text(
                          AppMessages.text(context, "显示无可用线"),
                          style: TextStyle(color: Colors.white70, fontSize: 12),
                        ),
                        Switch.adaptive(
                          value: _showUnavailableSources,
                          onChanged: (value) => setState(() {
                            _showUnavailableSources = value;
                            _applyFilters();
                          }),
                        ),
                      ],
                    ),
                  ),
                  _buildIpv6SourceToggle(),
                  const SizedBox(width: 6),
                  // Previous channel toggle button
                  if (_previousChannelId != null &&
                      _filteredChannels.any((c) => c.id == _previousChannelId))
                    IconButton(
                      icon: const Icon(
                        Icons.swap_horiz_rounded,
                        color: Colors.white70,
                      ),
                      tooltip: AppMessages.text(context, "返回上一个频道"),
                      onPressed: _goBackChannel,
                    ),
                  // Cast icon removed — available in fullscreen player
                ],
              ),
            ),
          ),
          const Spacer(),
          const WeatherClockWidget(),
        ],
      ),
    );
  }

  Widget _buildIpv6SourceToggle() {
    final active = _hideIpv6Sources;
    return Tooltip(
      message: active
          ? AppMessages.text(context, "点击显示 IPv6 源")
          : AppMessages.text(context, "点击隐藏 IPv6 源"),
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          borderRadius: BorderRadius.circular(8),
          onTap: () => unawaited(_setHideIpv6Sources(!active)),
          child: Container(
            height: 32,
            padding: const EdgeInsets.only(left: 9, right: 2),
            decoration: BoxDecoration(
              color: active
                  ? BobTvPalette.action.withValues(alpha: 0.24)
                  : Colors.white.withValues(alpha: 0.07),
              borderRadius: BorderRadius.circular(8),
              border: Border.all(
                color: active
                    ? BobTvPalette.accent.withValues(alpha: 0.7)
                    : Colors.white12,
              ),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(
                  Icons.language_rounded,
                  size: 15,
                  color: active ? BobTvPalette.accent : Colors.white54,
                ),
                const SizedBox(width: 5),
                Text(
                  AppMessages.text(context, "隐藏 IPv6"),
                  style: TextStyle(
                    fontSize: 11,
                    fontWeight: FontWeight.w500,
                    color: active ? Colors.white : Colors.white60,
                  ),
                ),
                SizedBox(
                  width: 38,
                  child: IgnorePointer(
                    child: Transform.scale(
                      scale: 0.65,
                      child: Switch(
                        value: active,
                        onChanged: (_) {},
                        activeThumbColor: BobTvPalette.accent,
                        activeTrackColor: BobTvPalette.action.withValues(
                          alpha: 0.75,
                        ),
                      ),
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  /// Top section: video preview on left, programme + status info on right.
  Widget _buildPreviewRow() {
    final playerService = ref.watch(playerServiceProvider);
    final programme = _previewChannel != null
        ? _getEpgProgramme(_previewChannel!)
        : null;
    final nextProg = _previewChannel != null
        ? _getNextProgramme(_previewChannel!)
        : null;

    return SizedBox(
      height: 200,
      child: Padding(
        padding: const EdgeInsets.only(left: 16, right: 16, top: 4),
        child: Row(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            // Video preview (left, 16:9 aspect in 200px height ≈ 356px wide)
            SizedBox(
              width: 356,
              child: Container(
                decoration: BoxDecoration(
                  color: Colors.black,
                  borderRadius: BorderRadius.circular(12),
                ),
                clipBehavior: Clip.antiAlias,
                child: _previewChannel == null
                    ? Center(
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            Icon(
                              Icons.tv_rounded,
                              size: 48,
                              color: Colors.white24,
                            ),
                            SizedBox(height: 8),
                            Text(
                              AppMessages.text(context, "请选择频道"),
                              style: TextStyle(
                                color: Colors.white38,
                                fontSize: 13,
                              ),
                            ),
                          ],
                        ),
                      )
                    : GestureDetector(
                        onTap: () => _goFullscreen(_previewChannel!),
                        onSecondaryTapUp: (details) =>
                            _showCurrentRouteMenu(details.globalPosition),
                        child: Stack(
                          fit: StackFit.expand,
                          children: [
                            _buildActiveVideo(),
                            Positioned(
                              right: 8,
                              bottom: 8,
                              child: _buildPreviewVolumeControl(),
                            ),
                            // Channel info overlay removed — info shown in panel to the right
                            if (_showVolumeOverlay)
                              Positioned(
                                top: 8,
                                right: 8,
                                child: Container(
                                  padding: const EdgeInsets.symmetric(
                                    horizontal: 8,
                                    vertical: 4,
                                  ),
                                  decoration: BoxDecoration(
                                    color: Colors.black87,
                                    borderRadius: BorderRadius.circular(6),
                                  ),
                                  child: Row(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      Icon(
                                        _volume == 0
                                            ? Icons.volume_off
                                            : _volume < 50
                                            ? Icons.volume_down
                                            : Icons.volume_up,
                                        color: Colors.white,
                                        size: 16,
                                      ),
                                      const SizedBox(width: 4),
                                      Text(
                                        '${_volume.round()}%',
                                        style: const TextStyle(
                                          color: Colors.white,
                                          fontSize: 12,
                                          fontWeight: FontWeight.bold,
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              ),
                          ],
                        ),
                      ),
              ),
            ),
            const SizedBox(width: 12),
            // Programme info + controls (right side)
            Expanded(
              child: _previewChannel == null
                  ? const SizedBox.shrink()
                  : Container(
                      padding: const EdgeInsets.all(12),
                      decoration: BoxDecoration(
                        color: BobTvPalette.raised,
                        borderRadius: BorderRadius.circular(12),
                      ),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: [
                          // Top row: name+group left, badges+provider+time right
                          Row(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            children: [
                              Expanded(
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text(
                                      _channelDisplayName(_previewChannel!),
                                      style: const TextStyle(
                                        color: Colors.white,
                                        fontWeight: FontWeight.bold,
                                        fontSize: 15,
                                      ),
                                      overflow: TextOverflow.ellipsis,
                                    ),
                                    if (_previewChannel!.groupTitle != null &&
                                        _previewChannel!.groupTitle!.isNotEmpty)
                                      Text(
                                        _previewChannel!.groupTitle!,
                                        style: const TextStyle(
                                          color: Colors.white38,
                                          fontSize: 11,
                                        ),
                                        overflow: TextOverflow.ellipsis,
                                      ),
                                  ],
                                ),
                              ),
                              // Stream info badges + provider + time
                              Column(
                                crossAxisAlignment: CrossAxisAlignment.end,
                                children: [
                                  Row(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      _StreamInfoBadges(
                                        playerService: playerService,
                                      ),
                                      if (_getProviderName(
                                        _previewChannel!.providerId,
                                      ).isNotEmpty) ...[
                                        const SizedBox(width: 6),
                                        Container(
                                          padding: const EdgeInsets.symmetric(
                                            horizontal: 6,
                                            vertical: 2,
                                          ),
                                          decoration: BoxDecoration(
                                            color: BobTvPalette.action
                                                .withValues(alpha: 0.2),
                                            borderRadius: BorderRadius.circular(
                                              4,
                                            ),
                                          ),
                                          child: Text(
                                            _getProviderName(
                                              _previewChannel!.providerId,
                                            ),
                                            style: const TextStyle(
                                              fontSize: 10,
                                              color: BobTvPalette.accent,
                                              fontWeight: FontWeight.w600,
                                            ),
                                          ),
                                        ),
                                      ],
                                    ],
                                  ),
                                  const SizedBox(height: 4),
                                  Text(
                                    _formatTime(DateTime.now()),
                                    style: const TextStyle(
                                      color: Colors.white60,
                                      fontSize: 11,
                                    ),
                                  ),
                                ],
                              ),
                            ],
                          ),
                          const SizedBox(height: 4),
                          ValueListenableBuilder<RouteSearchProgress?>(
                            valueListenable: playerService.routeSearchProgress,
                            builder: (context, progress, _) {
                              if (progress == null) {
                                return const SizedBox.shrink();
                              }
                              return Text(
                                progress.total > 0
                                    ? AppMessages.text(
                                        context,
                                        "{0} {1}/{2} 路",
                                        [
                                          AppMessages.text(
                                            context,
                                            progress.stage,
                                          ),
                                          progress.index,
                                          progress.total,
                                        ],
                                      )
                                    : AppMessages.text(context, progress.stage),
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                                style: const TextStyle(
                                  color: BobTvPalette.accent,
                                  fontSize: 11,
                                ),
                              );
                            },
                          ),
                          // Now playing
                          if (programme != null) ...[
                            Row(
                              children: [
                                const Icon(
                                  Icons.play_circle_outline,
                                  size: 14,
                                  color: Colors.cyanAccent,
                                ),
                                const SizedBox(width: 4),
                                Expanded(
                                  child: Text(
                                    programme.title,
                                    style: const TextStyle(
                                      color: Colors.white,
                                      fontSize: 13,
                                    ),
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                ),
                              ],
                            ),
                            Text(
                              _programmeTimeRange(
                                    programme,
                                    timeshiftHours:
                                        _epgTimeshifts[_previewChannel!.id] ??
                                        0,
                                  ) ??
                                  '',
                              style: const TextStyle(
                                color: Colors.white38,
                                fontSize: 11,
                              ),
                            ),
                          ],
                          if (programme != null &&
                              programme.description != null &&
                              programme.description!.isNotEmpty)
                            Padding(
                              padding: const EdgeInsets.only(top: 4),
                              child: Text(
                                programme.description!,
                                style: const TextStyle(
                                  color: Colors.white54,
                                  fontSize: 11,
                                ),
                                maxLines: 1,
                                overflow: TextOverflow.ellipsis,
                              ),
                            ),
                          // Episode info + IMDB link
                          if (programme != null &&
                              programme.episodeNum != null &&
                              programme.episodeNum!.isNotEmpty)
                            Padding(
                              padding: const EdgeInsets.only(top: 4),
                              child: Builder(
                                builder: (_) {
                                  _resolveImdbId(programme.title);
                                  final hasExact =
                                      _imdbIdCache[programme.title
                                          .toLowerCase()] !=
                                      null;
                                  return GestureDetector(
                                    onTap: () => launchUrl(
                                      Uri.parse(
                                        _imdbUrl(
                                          programme.title,
                                          programme.episodeNum,
                                        ),
                                      ),
                                    ),
                                    child: Row(
                                      children: [
                                        Text(
                                          _parseEpisodeLabel(
                                                programme.episodeNum,
                                              ) ??
                                              programme.episodeNum!,
                                          style: const TextStyle(
                                            color: Colors.white60,
                                            fontSize: 11,
                                          ),
                                        ),
                                        const SizedBox(width: 8),
                                        Text(
                                          hasExact
                                              ? AppMessages.text(
                                                  context,
                                                  "IMDb ↗",
                                                )
                                              : AppMessages.text(
                                                  context,
                                                  "IMDb 🔍",
                                                ),
                                          style: const TextStyle(
                                            color: Colors.amber,
                                            fontSize: 11,
                                            decoration:
                                                TextDecoration.underline,
                                          ),
                                        ),
                                      ],
                                    ),
                                  );
                                },
                              ),
                            ),
                          // Next up
                          if (nextProg != null)
                            Padding(
                              padding: const EdgeInsets.only(top: 6),
                              child: Row(
                                children: [
                                  Text(
                                    AppMessages.text(context, "接下来："),
                                    style: TextStyle(
                                      color: Colors.white38,
                                      fontSize: 11,
                                    ),
                                  ),
                                  Expanded(
                                    child: Text(
                                      '${nextProg.title}  ${_programmeTimeRange(nextProg, timeshiftHours: _epgTimeshifts[_previewChannel!.id] ?? 0) ?? ''}',
                                      style: const TextStyle(
                                        color: Colors.white54,
                                        fontSize: 11,
                                      ),
                                      overflow: TextOverflow.ellipsis,
                                    ),
                                  ),
                                ],
                              ),
                            ),
                          const Spacer(),
                          // Bottom row: status + controls
                          Row(
                            children: [
                              // Buffering status
                              StreamBuilder<bool>(
                                stream: playerService.bufferingStream,
                                builder: (context, snapshot) {
                                  final buffering = snapshot.data ?? false;
                                  return Row(
                                    mainAxisSize: MainAxisSize.min,
                                    children: [
                                      if (buffering)
                                        const SizedBox(
                                          width: 12,
                                          height: 12,
                                          child: CircularProgressIndicator(
                                            strokeWidth: 1.5,
                                            color: Colors.orangeAccent,
                                          ),
                                        )
                                      else
                                        const Icon(
                                          Icons.signal_cellular_alt,
                                          size: 14,
                                          color: Colors.green,
                                        ),
                                      const SizedBox(width: 4),
                                      Text(
                                        buffering
                                            ? AppMessages.text(context, "缓冲中")
                                            : AppMessages.text(context, "正常"),
                                        style: TextStyle(
                                          color: buffering
                                              ? Colors.orangeAccent
                                              : Colors.green,
                                          fontSize: 11,
                                        ),
                                      ),
                                    ],
                                  );
                                },
                              ),
                              const SizedBox(width: 4),
                              // Audio indicator
                              StreamBuilder<bool>(
                                stream: playerService.hasAudioStream,
                                builder: (context, snapshot) {
                                  final hasAudio = snapshot.data ?? true;
                                  if (hasAudio) return const SizedBox.shrink();
                                  return Tooltip(
                                    message: AppMessages.text(
                                      context,
                                      "未检测到音轨",
                                    ),
                                    child: Icon(
                                      Icons.volume_off_rounded,
                                      size: 14,
                                      color: Colors.redAccent,
                                    ),
                                  );
                                },
                              ),
                              const Spacer(),
                              // Debug info
                              SizedBox(
                                height: 28,
                                width: 28,
                                child: ExcludeFocus(
                                  excluding: Platform.isAndroid,
                                  child: IconButton(
                                    onPressed: () {
                                      if (_previewChannel == null) return;
                                      final ps = ref.read(
                                        playerServiceProvider,
                                      );
                                      ChannelDebugDialog.show(
                                        context,
                                        _previewChannel!,
                                        ps,
                                        mappedEpgId: _getEpgId(
                                          _previewChannel!,
                                        ),
                                        originalName:
                                            _previewChannel!.tvgName ??
                                            _previewChannel!.name,
                                        currentProviderName: ref
                                            .read(streamAlternativesProvider)
                                            .providerName(
                                              _previewChannel!.providerId,
                                            ),
                                        alternatives: _getFailoverAlts(
                                          _previewChannel!,
                                        ),
                                      );
                                    },
                                    icon: const Icon(
                                      Icons.info_outline,
                                      size: 16,
                                    ),
                                    padding: EdgeInsets.zero,
                                    color: Colors.white70,
                                    tooltip: AppMessages.text(
                                      context,
                                      "频道诊断信息",
                                    ),
                                  ),
                                ),
                              ),
                              if (!_allowsAudioOnly(_previewChannel!))
                                _buildPreviewSubtitleButton(),
                              ExcludeFocus(
                                excluding: Platform.isAndroid,
                                child: PlayerPresentationButtons(
                                  compact: true,
                                  showWindowPin: PlatformInfo.isDesktop,
                                  onWindowPlayback: PlatformInfo.isDesktop
                                      ? () => _openPlayer(
                                          _previewChannel!,
                                          startFullscreen: false,
                                        )
                                      : null,
                                  onFullscreen: () =>
                                      _goFullscreen(_previewChannel!),
                                ),
                              ),
                            ],
                          ),
                        ],
                      ),
                    ),
            ),
          ],
        ),
      ),
    );
  }

  /// Extract quality tag (UHD/4K/FHD/HD/SD) from channel name and return a badge widget.
  Widget? _qualityBadge(String name) {
    final upper = name.toUpperCase();
    String? label;
    Color? color;
    if (upper.contains('4K') || upper.contains('UHD')) {
      label = 'UHD';
      color = const Color(0xFF9B59B6);
    } else if (upper.contains('FHD') ||
        upper.contains('FULLHD') ||
        upper.contains('FULL HD')) {
      label = 'FHD';
      color = const Color(0xFF2ECC71);
    } else if (RegExp(r'\bHD\b').hasMatch(upper)) {
      label = 'HD';
      color = const Color(0xFF3498DB);
    } else if (RegExp(r'\bSD\b').hasMatch(upper)) {
      label = 'SD';
      color = const Color(0xFF95A5A6);
    }
    if (label == null) return null;
    return Container(
      margin: const EdgeInsets.only(left: 6),
      padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 1),
      decoration: BoxDecoration(
        color: color!.withValues(alpha: 0.25),
        borderRadius: BorderRadius.circular(3),
        border: Border.all(color: color.withValues(alpha: 0.6), width: 0.5),
      ),
      child: Text(
        label,
        style: TextStyle(
          fontSize: 9,
          fontWeight: FontWeight.bold,
          color: color,
        ),
      ),
    );
  }

  Widget _buildSidebar() {
    final width = _sidebarExpanded ? 220.0 : 44.0;
    return AnimatedContainer(
      duration: const Duration(milliseconds: 200),
      width: width,
      clipBehavior: Clip.hardEdge,
      decoration: const BoxDecoration(color: BobTvPalette.panel),
      child: FocusScope(
        node: _sidebarFocusNode,
        child: Column(
          children: [
            // Toggle button
            InkWell(
              onTap: () => setState(() => _sidebarExpanded = !_sidebarExpanded),
              child: Container(
                height: 36,
                padding: const EdgeInsets.symmetric(horizontal: 8),
                alignment: _sidebarExpanded
                    ? Alignment.centerRight
                    : Alignment.center,
                child: Icon(
                  _sidebarExpanded
                      ? Icons.chevron_left_rounded
                      : Icons.chevron_right_rounded,
                  color: Colors.white38,
                  size: 20,
                ),
              ),
            ),
            if (_sidebarExpanded) ...[
              // Search field — only on iOS (Android TV uses D-pad nav, desktop uses top bar)
              if (Platform.isIOS) ...[
                Padding(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 8,
                    vertical: 4,
                  ),
                  child: SizedBox(
                    height: 30,
                    child: TextFormField(
                      controller: _sidebarSearchController,
                      style: const TextStyle(color: Colors.white, fontSize: 12),
                      decoration: InputDecoration(
                        hintText: AppMessages.text(context, "搜索频道…"),
                        hintStyle: const TextStyle(
                          color: Colors.white24,
                          fontSize: 12,
                        ),
                        prefixIcon: const Icon(
                          Icons.search_rounded,
                          size: 14,
                          color: Colors.white24,
                        ),
                        prefixIconConstraints: const BoxConstraints(
                          minWidth: 30,
                        ),
                        suffixIcon: _sidebarSearchQuery.isNotEmpty
                            ? GestureDetector(
                                onTap: () {
                                  _sidebarSearchController.clear();
                                  setState(() => _sidebarSearchQuery = '');
                                },
                                child: const Icon(
                                  Icons.close_rounded,
                                  size: 14,
                                  color: Colors.white24,
                                ),
                              )
                            : null,
                        suffixIconConstraints: const BoxConstraints(
                          minWidth: 30,
                        ),
                        filled: true,
                        fillColor: Colors.white.withValues(alpha: 0.06),
                        contentPadding: const EdgeInsets.symmetric(
                          horizontal: 8,
                        ),
                        border: OutlineInputBorder(
                          borderRadius: BorderRadius.circular(6),
                          borderSide: BorderSide.none,
                        ),
                      ),
                      onChanged: (v) {
                        setState(() {
                          _sidebarSearchQuery = v.toLowerCase();
                          _applyFilters();
                        });
                      },
                    ),
                  ),
                ),
                const Divider(height: 1, color: Colors.white10),
              ],
            ],
            // Tree content
            Expanded(
              child: _sidebarExpanded
                  ? _buildSidebarTree()
                  : _buildCollapsedSidebar(),
            ),
            const Divider(height: 1, color: Colors.white10),
            // Version watermark
            Padding(
              padding: const EdgeInsets.symmetric(vertical: 8, horizontal: 8),
              child: Text(
                _sidebarExpanded
                    ? AppMessages.text(context, "BobTV v{0}", [
                        bobTvDisplayVersion,
                      ])
                    : 'v$bobTvDisplayVersion',
                style: const TextStyle(
                  fontSize: 10,
                  color: Colors.white24,
                  letterSpacing: 0.5,
                ),
                textAlign: TextAlign.center,
                overflow: TextOverflow.ellipsis,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildCollapsedSidebar() {
    final isFav =
        _selectedGroup == 'Favorites' || _selectedGroup.startsWith('fav:');
    return ListView(
      padding: const EdgeInsets.symmetric(vertical: 4),
      children: [
        _sidebarIcon(Icons.star_rounded, '收藏', isFav, () {
          _selectGroupAndPlayFirst('Favorites');
        }),
        const Divider(height: 1, color: Colors.white10),
        _sidebarIcon(Icons.folder_rounded, '内容分类', !isFav, () {
          setState(() => _sidebarExpanded = true);
        }),
      ],
    );
  }

  Widget _sidebarIcon(
    IconData icon,
    String tooltip,
    bool active,
    VoidCallback onTap,
  ) {
    return Tooltip(
      message: tooltip,
      preferBelow: false,
      child: Focus(
        onKeyEvent: (node, event) {
          if (event is! KeyDownEvent) return KeyEventResult.ignored;
          if (event.logicalKey == LogicalKeyboardKey.arrowRight) {
            _firstChannelFocusNode.requestFocus();
            return KeyEventResult.handled;
          }
          if (event.logicalKey == LogicalKeyboardKey.select ||
              event.logicalKey == LogicalKeyboardKey.enter) {
            onTap();
            return KeyEventResult.handled;
          }
          return KeyEventResult.ignored;
        },
        child: Builder(
          builder: (context) {
            final hasFocus = Focus.of(context).hasFocus;
            return InkWell(
              onTap: onTap,
              child: Container(
                height: 36,
                alignment: Alignment.center,
                decoration: BoxDecoration(
                  color: active
                      ? Colors.white.withValues(alpha: 0.08)
                      : Colors.transparent,
                  border: hasFocus
                      ? Border.all(color: Colors.purpleAccent, width: 1.5)
                      : null,
                  borderRadius: BorderRadius.circular(4),
                ),
                child: Icon(
                  icon,
                  size: 18,
                  color: active ? Colors.white : Colors.white38,
                ),
              ),
            );
          },
        ),
      ),
    );
  }

  Widget _buildSidebarSectionLabel(String label) => Padding(
    padding: const EdgeInsets.fromLTRB(12, 10, 12, 4),
    child: Text(
      label,
      style: const TextStyle(
        color: Colors.white38,
        fontSize: 11,
        fontWeight: FontWeight.w600,
      ),
    ),
  );

  Widget _buildSidebarTree() {
    final q = _sidebarSearchQuery;
    final filteredCountries = q.isEmpty
        ? _internationalCountries
        : _internationalCountries
              .where((country) => country.toLowerCase().contains(q))
              .toList();
    final filteredGroups = q.isEmpty
        ? _groups
        : _groups
              .where(
                (g) =>
                    g.toLowerCase().contains(q) ||
                    (g == '国际' && filteredCountries.isNotEmpty),
              )
              .toList();
    final filteredProvinceGroups = filteredGroups
        .where(ChannelCategoryClassifier.provinceCategories.contains)
        .toList();
    final filteredMainGroups = filteredGroups
        .where(
          (group) =>
              !ChannelCategoryClassifier.provinceCategories.contains(group),
        )
        .toList();
    final filteredFavs = q.isEmpty
        ? _favoriteLists
        : _favoriteLists
              .where((l) => l.name.toLowerCase().contains(q))
              .toList();
    final showFavSection =
        q.isEmpty || filteredFavs.isNotEmpty || 'favorites 收藏'.contains(q);

    return ListView(
      padding: const EdgeInsets.symmetric(vertical: 4),
      children: [
        if (showFavSection)
          _buildTreeSection('favorites', Icons.star_rounded, '收藏', [
            if (q.isEmpty || 'favorites 收藏'.contains(q))
              _buildTreeItem(
                '全部收藏',
                'Favorites',
                Icons.star_rounded,
                indent: 1,
              ),
            for (final list in filteredFavs)
              _buildTreeItem(
                list.name,
                'fav:${list.id}',
                Icons.star_outline_rounded,
                indent: 1,
                onSecondaryTap: () => _renameFavoriteList(list),
              ),
            if (q.isEmpty)
              _buildTreeAction(
                '新建收藏夹…',
                Icons.add_rounded,
                () => _showManageFavoritesDialog(),
                indent: 1,
              ),
          ]),
        if (showFavSection && filteredGroups.isNotEmpty)
          const Divider(height: 1, color: Colors.white10),
        if (filteredGroups.isNotEmpty) _buildSidebarSectionLabel('国家或地区'),
        if (filteredGroups.isNotEmpty)
          _buildTreeSection('groups', Icons.folder_rounded, '频道分类', [
            if (filteredProvinceGroups.isNotEmpty ||
                filteredMainGroups.any(
                  (g) => const ['央视', '广播', '数字'].contains(g),
                ))
              _buildTreeSection('china', Icons.map_rounded, '中国', [
                if (filteredMainGroups.contains('央视'))
                  _buildTreeItem(
                    '央视',
                    '央视',
                    null,
                    indent: 1,
                    focusNode: _sidebarAllItemFocusNode,
                  ),
                if (filteredProvinceGroups.isNotEmpty)
                  _buildTreeSection(
                    'regions',
                    Icons.map_rounded,
                    '地方（省份） (${filteredProvinceGroups.length})',
                    [
                      for (final group in filteredProvinceGroups)
                        _buildTreeItem(group, group, null, indent: 2),
                    ],
                  ),
                for (final group in const ['数字', '广播'])
                  if (filteredMainGroups.contains(group))
                    _buildTreeItem(group, group, null, indent: 1),
              ]),
            if (filteredMainGroups.contains('其他'))
              _buildTreeItem('其他', '其他', Icons.help_outline_rounded, indent: 1),
            if (filteredMainGroups.contains('国际')) ...[
              _buildTreeItem('国际频道', '国际', Icons.public_rounded, indent: 1),
              if (_selectedGroup == '国际') ...[
                for (final country in filteredCountries) ...[
                  _buildTreeItem(
                    country,
                    'international-country:$country',
                    null,
                    indent: 2,
                    onSelect: () => _selectInternationalCountry(country),
                    selectedOverride: country == _selectedInternationalCountry,
                  ),
                  if (country == _selectedInternationalCountry)
                    for (final media in ['电视', '广播'])
                      _buildTreeItem(
                        media,
                        'international-media:$media',
                        null,
                        indent: 3,
                        onSelect: () => _selectInternationalMedia(media),
                        selectedOverride: media == _selectedInternationalMedia,
                      ),
                  if (country == _selectedInternationalCountry &&
                      _selectedInternationalMedia == '电视')
                    for (final genre
                        in _internationalGenresForSelectedCountry())
                      _buildTreeItem(
                        genre,
                        'international-genre:$genre',
                        null,
                        indent: 3,
                        onSelect: () => _selectInternationalGenre(genre),
                        selectedOverride: genre == _selectedInternationalGenre,
                      ),
                ],
              ],
            ],
          ]),
        // Shows & Movies
        const Divider(height: 1, color: Colors.white10),
        _buildTreeItem('影视资料', 'action:shows', Icons.movie_rounded, indent: 0),
        // Quick actions
        const Divider(height: 1, color: Colors.white10),
        _buildTreeItem(
          '录像',
          'action:recordings',
          Icons.videocam_rounded,
          indent: 0,
        ),
        _buildTreeItem(
          '打开文件',
          'action:play_file',
          Icons.play_circle_outline_rounded,
          indent: 0,
        ),
        _buildTreeItem(
          '播放网址',
          'action:play_url',
          Icons.link_rounded,
          indent: 0,
        ),
      ],
    );
  }

  Widget _buildTreeSection(
    String sectionKey,
    IconData icon,
    String label,
    List<Widget> children, {
    String? filterKey,
  }) {
    final expanded = _expandedSections.contains(sectionKey);
    final isSelected = filterKey != null && _selectedGroup == filterKey;
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: [
        Focus(
          onKeyEvent: (node, event) {
            if (event is! KeyDownEvent) return KeyEventResult.ignored;
            if (event.logicalKey == LogicalKeyboardKey.arrowRight) {
              _firstChannelFocusNode.requestFocus();
              return KeyEventResult.handled;
            }
            if (event.logicalKey == LogicalKeyboardKey.select ||
                event.logicalKey == LogicalKeyboardKey.enter) {
              if (filterKey != null && children.isEmpty) {
                _selectGroupAndPlayFirst(filterKey);
              }
              setState(() {
                if (expanded) {
                  _expandedSections.remove(sectionKey);
                } else {
                  _expandedSections.add(sectionKey);
                }
              });
              return KeyEventResult.handled;
            }
            return KeyEventResult.ignored;
          },
          child: Builder(
            builder: (context) {
              final hasFocus = Focus.of(context).hasFocus;
              return InkWell(
                onTap: () {
                  if (filterKey != null && children.isEmpty) {
                    _selectGroupAndPlayFirst(filterKey);
                  }
                  setState(() {
                    if (expanded) {
                      _expandedSections.remove(sectionKey);
                    } else {
                      _expandedSections.add(sectionKey);
                    }
                  });
                },
                child: Container(
                  decoration: BoxDecoration(
                    border: hasFocus
                        ? Border.all(color: Colors.purpleAccent, width: 1.5)
                        : null,
                    borderRadius: BorderRadius.circular(4),
                  ),
                  padding: const EdgeInsets.symmetric(
                    horizontal: 8,
                    vertical: 6,
                  ),
                  child: Row(
                    children: [
                      Icon(
                        expanded
                            ? Icons.expand_more_rounded
                            : Icons.chevron_right_rounded,
                        size: 16,
                        color: Colors.white38,
                      ),
                      const SizedBox(width: 4),
                      Icon(
                        icon,
                        size: 14,
                        color: isSelected ? Colors.amber : Colors.white54,
                      ),
                      const SizedBox(width: 6),
                      Expanded(
                        child: Text(
                          label,
                          style: TextStyle(
                            fontSize: 11,
                            fontWeight: FontWeight.w600,
                            color: isSelected ? Colors.white : Colors.white54,
                            letterSpacing: 0.5,
                          ),
                          overflow: TextOverflow.ellipsis,
                        ),
                      ),
                    ],
                  ),
                ),
              );
            },
          ),
        ),
        if (expanded) ...children,
      ],
    );
  }

  void _handleQuickAction(String action) {
    switch (action) {
      case 'recordings':
        _showRecordings();
        break;
      case 'play_file':
        _playLocalFile();
        break;
      case 'shows':
        context.push('/shows');
        break;
      case 'play_url':
        _playUrlStream();
        break;
    }
  }

  Future<void> _showRecordings() async {
    final prefs = await SharedPreferences.getInstance();
    final folder = prefs.getString('recordings_folder');
    if (!mounted) return;
    if (folder == null || folder.isEmpty) {
      final messenger = ScaffoldMessenger.of(context);
      messenger.clearSnackBars();
      messenger.showSnackBar(
        countdownSnackBar(
          AppMessages.text(context, "No recordings found."),
          seconds: 5,
        ),
      );
      return;
    }
    // List recordings from the folder
    final dir = Directory(folder);
    if (!await dir.exists()) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(AppMessages.text(context, "No recordings found.")),
            duration: Duration(seconds: 5),
          ),
        );
      }
      return;
    }
    final files = await dir
        .list()
        .where(
          (f) =>
              f.path.endsWith('.mp4') ||
              f.path.endsWith('.ts') ||
              f.path.endsWith('.mkv'),
        )
        .toList();
    if (!mounted) return;
    if (files.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(AppMessages.text(context, "No recordings found.")),
          duration: Duration(seconds: 5),
        ),
      );
      return;
    }
    final picked = await showDialog<String>(
      context: context,
      builder: (ctx) => SimpleDialog(
        title: Text(AppMessages.text(context, "Recordings")),
        children: [
          for (final f in files)
            SimpleDialogOption(
              onPressed: () => Navigator.pop(ctx, f.path),
              child: Row(
                children: [
                  const Icon(
                    Icons.videocam_rounded,
                    size: 18,
                    color: Colors.white54,
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Text(
                      f.path.split('/').last,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                ],
              ),
            ),
        ],
      ),
    );
    if (picked != null && mounted) {
      final playerService = ref.read(playerServiceProvider);
      await playerService.play(picked);
      if (mounted) context.push('/player');
    }
  }

  Future<void> _playLocalFile() async {
    final result = await FilePicker.platform.pickFiles(
      type: FileType.custom,
      allowedExtensions: ['mp4', 'mkv', 'ts', 'avi', 'mov', 'm3u8', 'mpd'],
      dialogTitle: 'Choose a video file',
    );
    if (result != null && result.files.single.path != null && mounted) {
      final playerService = ref.read(playerServiceProvider);
      await playerService.play(result.files.single.path!);
      if (mounted) context.push('/player');
    }
  }

  Future<void> _playUrlStream() async {
    final controller = TextEditingController();
    final url = await showDialog<String>(
      context: context,
      builder: (ctx) {
        return StatefulBuilder(
          builder: (ctx, setDialogState) {
            final bottomInset = MediaQuery.of(ctx).viewInsets.bottom;
            return AnimatedPadding(
              duration: const Duration(milliseconds: 200),
              padding: EdgeInsets.only(bottom: bottomInset),
              child: AlertDialog(
                title: Text(AppMessages.text(context, "Play Network Stream")),
                content: SizedBox(
                  width: 500,
                  child: TextField(
                    controller: controller,
                    autofocus: true,
                    keyboardType: TextInputType.url,
                    decoration: InputDecoration(
                      hintText: AppMessages.text(
                        context,
                        "http:// or rtsp:// stream URL",
                      ),
                      isDense: true,
                    ),
                    onSubmitted: (v) => Navigator.pop(ctx, v.trim()),
                  ),
                ),
                actions: [
                  TextButton(
                    onPressed: () => Navigator.pop(ctx),
                    child: Text(AppMessages.text(context, "Cancel")),
                  ),
                  FilledButton(
                    onPressed: () => Navigator.pop(ctx, controller.text.trim()),
                    child: Text(AppMessages.text(context, "Play")),
                  ),
                ],
              ),
            );
          },
        );
      },
    );
    if (url != null && url.isNotEmpty && mounted) {
      final playerService = ref.read(playerServiceProvider);
      await playerService.play(url);
      if (mounted) context.push('/player');
    }
  }

  Widget _buildTreeItem(
    String label,
    String filterKey,
    IconData? icon, {
    int indent = 0,
    VoidCallback? onSecondaryTap,
    Widget? trailing,
    FocusNode? focusNode,
    VoidCallback? onSelect,
    bool? selectedOverride,
  }) {
    final isSelected = selectedOverride ?? _selectedGroup == filterKey;
    return GestureDetector(
      onSecondaryTap: onSecondaryTap,
      child: Focus(
        focusNode: focusNode,
        autofocus: isSelected && Platform.isAndroid,
        onKeyEvent: (node, event) {
          if (event is! KeyDownEvent) return KeyEventResult.ignored;
          if (event.logicalKey == LogicalKeyboardKey.arrowRight) {
            // RIGHT from sidebar → focus channel list
            _firstChannelFocusNode.requestFocus();
            return KeyEventResult.handled;
          }
          if (event.logicalKey == LogicalKeyboardKey.select ||
              event.logicalKey == LogicalKeyboardKey.enter) {
            if (filterKey.startsWith('action:')) {
              _handleQuickAction(filterKey.substring(7));
              return KeyEventResult.handled;
            }
            if (onSelect != null) {
              onSelect();
            } else {
              _selectGroupAndPlayFirst(filterKey);
            }
            return KeyEventResult.handled;
          }
          return KeyEventResult.ignored;
        },
        child: Builder(
          builder: (context) {
            final hasFocus = Focus.of(context).hasFocus;
            return InkWell(
              onTap: () {
                // Handle quick actions
                if (filterKey.startsWith('action:')) {
                  _handleQuickAction(filterKey.substring(7));
                  return;
                }
                if (onSelect != null) {
                  onSelect();
                } else {
                  _selectGroupAndPlayFirst(filterKey);
                }
              },
              child: Container(
                height: 30,
                padding: EdgeInsets.only(
                  left: 12.0 + (indent * 16.0),
                  right: 8,
                ),
                decoration: BoxDecoration(
                  color: isSelected
                      ? Colors.white.withValues(alpha: 0.1)
                      : Colors.transparent,
                  border: hasFocus
                      ? Border.all(color: Colors.purpleAccent, width: 1.5)
                      : null,
                  borderRadius: BorderRadius.circular(4),
                ),
                alignment: Alignment.centerLeft,
                child: Row(
                  children: [
                    if (icon != null) ...[
                      Icon(
                        icon,
                        size: 13,
                        color: isSelected ? Colors.amber : Colors.white38,
                      ),
                      const SizedBox(width: 6),
                    ],
                    Expanded(
                      child: Text(
                        AppMessages.category(context, label),
                        style: TextStyle(
                          fontSize: 12,
                          color: isSelected ? Colors.white : Colors.white60,
                          fontWeight: isSelected
                              ? FontWeight.w600
                              : FontWeight.normal,
                        ),
                        overflow: TextOverflow.ellipsis,
                      ),
                    ),
                    if (trailing != null) trailing,
                  ],
                ),
              ),
            );
          },
        ),
      ),
    );
  }

  Widget _buildTreeAction(
    String label,
    IconData icon,
    VoidCallback onTap, {
    int indent = 0,
  }) {
    return InkWell(
      onTap: onTap,
      child: Container(
        height: 28,
        padding: EdgeInsets.only(left: 12.0 + (indent * 16.0), right: 8),
        alignment: Alignment.centerLeft,
        child: Row(
          children: [
            Icon(icon, size: 13, color: Colors.white24),
            const SizedBox(width: 6),
            Text(
              label,
              style: const TextStyle(
                fontSize: 11,
                color: Colors.white30,
                fontStyle: FontStyle.italic,
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _buildChannelList() {
    if (_filteredChannels.isEmpty) {
      final isFavorites =
          _selectedGroup == 'Favorites' || _selectedGroup.startsWith('fav:');
      return Center(
        child: Text(
          isFavorites
              ? AppMessages.text(context, "暂无收藏频道，点击频道的星号即可收藏")
              : AppMessages.text(context, "当前分类暂无频道"),
          style: const TextStyle(color: Colors.white38),
        ),
      );
    }

    // Equivalent routes stay hidden behind one channel row.
    final failoverGroupWidgets = <Widget>[];

    final listWidget = ListView.builder(
      controller: _channelListController,
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      itemCount:
          _filteredChannels.length +
          (failoverGroupWidgets.isNotEmpty
              ? failoverGroupWidgets.length + 1
              : 0),
      itemBuilder: (context, index) {
        // Inject failover group rows at the top
        if (failoverGroupWidgets.isNotEmpty) {
          if (index < failoverGroupWidgets.length) {
            return failoverGroupWidgets[index];
          }
          if (index == failoverGroupWidgets.length) {
            return const Divider(color: Colors.white12, height: 16);
          }
          index = index - failoverGroupWidgets.length - 1;
        }
        final channel = _filteredChannels[index];
        final isSelected = index == _selectedIndex;
        final isFavorited = _favoritedChannelIds.contains(channel.id);

        return Material(
          color: Colors.transparent,
          child: GestureDetector(
            onSecondaryTapUp: (details) =>
                _showCardRouteMenu(channel, details.globalPosition),
            child: Focus(
              focusNode: index == 0 ? _firstChannelFocusNode : null,
              autofocus: index == 0 && Platform.isAndroid,
              onFocusChange: (hasFocus) {
                if (hasFocus && Platform.isAndroid) _selectChannel(index);
              },
              onKeyEvent: (node, event) {
                // Track this node so sidebar can navigate back
                final key = event.logicalKey;
                final isCenterKey =
                    key == LogicalKeyboardKey.select ||
                    key == LogicalKeyboardKey.enter ||
                    key == LogicalKeyboardKey.gameButtonA;

                // Long-press CENTER on TV remote → enter/toggle multi-select
                if (Platform.isAndroid && isCenterKey) {
                  if (event is KeyDownEvent) {
                    _longPressChannelId = channel.id;
                    _longPressTimer?.cancel();
                    _longPressTimer = Timer(
                      const Duration(milliseconds: 400),
                      () {
                        if (!mounted) return;
                        setState(() {
                          if (!_multiSelectMode) {
                            _multiSelectMode = true;
                            _multiSelectedChannelIds = {channel.id};
                          } else {
                            if (_multiSelectedChannelIds.contains(channel.id)) {
                              _multiSelectedChannelIds.remove(channel.id);
                            } else {
                              _multiSelectedChannelIds.add(channel.id);
                            }
                          }
                        });
                        _longPressChannelId = null;
                      },
                    );
                    return KeyEventResult.handled;
                  }
                  if (event is KeyUpEvent) {
                    final wasLongPress = _longPressChannelId == null;
                    _longPressTimer?.cancel();
                    _longPressTimer = null;
                    _longPressChannelId = null;
                    if (wasLongPress) {
                      // Long-press already fired, consume the up event
                      return KeyEventResult.handled;
                    }
                    // Short press: toggle selection if in multi-select, else fullscreen
                    if (_multiSelectMode) {
                      setState(() {
                        if (_multiSelectedChannelIds.contains(channel.id)) {
                          _multiSelectedChannelIds.remove(channel.id);
                        } else {
                          _multiSelectedChannelIds.add(channel.id);
                        }
                      });
                    } else {
                      _goFullscreen(channel);
                    }
                    return KeyEventResult.handled;
                  }
                  return KeyEventResult.handled;
                }

                if (event is! KeyDownEvent) return KeyEventResult.ignored;
                // SHIFT+ENTER → toggle multi-select (keyboard/desktop)
                if (isCenterKey &&
                    HardwareKeyboard.instance.logicalKeysPressed.any(
                      (k) =>
                          k == LogicalKeyboardKey.shiftLeft ||
                          k == LogicalKeyboardKey.shiftRight,
                    )) {
                  setState(() {
                    if (!_multiSelectMode) {
                      _multiSelectMode = true;
                      _multiSelectedChannelIds = {channel.id};
                    } else {
                      if (_multiSelectedChannelIds.contains(channel.id)) {
                        _multiSelectedChannelIds.remove(channel.id);
                      } else {
                        _multiSelectedChannelIds.add(channel.id);
                      }
                    }
                  });
                  return KeyEventResult.handled;
                }
                // SELECT/ENTER → toggle in multi-select, else fullscreen
                if (isCenterKey) {
                  if (_multiSelectMode) {
                    setState(() {
                      if (_multiSelectedChannelIds.contains(channel.id)) {
                        _multiSelectedChannelIds.remove(channel.id);
                      } else {
                        _multiSelectedChannelIds.add(channel.id);
                      }
                    });
                  } else {
                    _goFullscreen(channel);
                  }
                  return KeyEventResult.handled;
                }
                // LEFT from channel list → focus sidebar
                if (key == LogicalKeyboardKey.arrowLeft) {
                  _sidebarAllItemFocusNode.requestFocus();
                  return KeyEventResult.handled;
                }
                // BACK exits multi-select mode on TV
                if (_multiSelectMode && key == LogicalKeyboardKey.goBack) {
                  setState(() {
                    _multiSelectMode = false;
                    _multiSelectedChannelIds.clear();
                  });
                  return KeyEventResult.handled;
                }
                // MENU/contextMenu → toggle multi-select for this channel
                if (key == LogicalKeyboardKey.contextMenu ||
                    key == LogicalKeyboardKey.f5) {
                  setState(() {
                    if (!_multiSelectMode) {
                      _multiSelectMode = true;
                      _multiSelectedChannelIds = {channel.id};
                    } else {
                      if (_multiSelectedChannelIds.contains(channel.id)) {
                        _multiSelectedChannelIds.remove(channel.id);
                      } else {
                        _multiSelectedChannelIds.add(channel.id);
                      }
                    }
                  });
                  return KeyEventResult.handled;
                }
                return KeyEventResult
                    .ignored; // Let Flutter handle UP/DOWN naturally
              },
              child: Builder(
                builder: (context) {
                  final focused = Focus.of(context).hasFocus;
                  final isMultiSelected =
                      _multiSelectMode &&
                      _multiSelectedChannelIds.contains(channel.id);
                  return InkWell(
                    onDoubleTap: () => _goFullscreen(channel),
                    onTap: () {
                      // Check modifier keys using both APIs for macOS compatibility
                      final hwPressed =
                          HardwareKeyboard.instance.logicalKeysPressed;
                      // ignore: deprecated_member_use
                      final rawPressed = RawKeyboard.instance.keysPressed;
                      final shiftOrCmd =
                          hwPressed.contains(LogicalKeyboardKey.shiftLeft) ||
                          hwPressed.contains(LogicalKeyboardKey.shiftRight) ||
                          hwPressed.contains(LogicalKeyboardKey.metaLeft) ||
                          hwPressed.contains(LogicalKeyboardKey.metaRight) ||
                          rawPressed.contains(LogicalKeyboardKey.shiftLeft) ||
                          rawPressed.contains(LogicalKeyboardKey.shiftRight) ||
                          rawPressed.contains(LogicalKeyboardKey.metaLeft) ||
                          rawPressed.contains(LogicalKeyboardKey.metaRight);
                      try {
                        File('/tmp/click_debug.log').writeAsStringSync(
                          '${DateTime.now()} TAP ch=${channel.name} shift=$shiftOrCmd multiMode=$_multiSelectMode hw=${hwPressed.map((k) => k.debugName).join(",")} raw=${rawPressed.map((k) => k.debugName).join(",")}\n',
                          mode: FileMode.append,
                        );
                      } catch (_) {}
                      if (shiftOrCmd) {
                        // Shift/Cmd+click: toggle multi-select
                        setState(() {
                          if (!_multiSelectMode) {
                            _multiSelectMode = true;
                            _multiSelectedChannelIds = {channel.id};
                          } else {
                            if (_multiSelectedChannelIds.contains(channel.id)) {
                              _multiSelectedChannelIds.remove(channel.id);
                            } else {
                              _multiSelectedChannelIds.add(channel.id);
                            }
                          }
                        });
                      } else if (_multiSelectMode) {
                        setState(() {
                          if (_multiSelectedChannelIds.contains(channel.id)) {
                            _multiSelectedChannelIds.remove(channel.id);
                          } else {
                            _multiSelectedChannelIds.add(channel.id);
                          }
                        });
                      } else {
                        _selectChannel(index);
                      }
                    },
                    onLongPress: _multiSelectMode
                        ? null
                        : () {
                            if (Platform.isAndroid) {
                              // TV: long-press enters multi-select
                              setState(() {
                                _multiSelectMode = true;
                                _multiSelectedChannelIds = {channel.id};
                              });
                            } else {
                              _goFullscreen(channel);
                            }
                          },
                    borderRadius: BorderRadius.circular(8),
                    child: Container(
                      padding: const EdgeInsets.symmetric(
                        horizontal: 10,
                        vertical: 8,
                      ),
                      decoration: BoxDecoration(
                        color: isMultiSelected
                            ? BobTvPalette.action.withValues(alpha: 0.25)
                            : isSelected
                            ? BobTvPalette.action.withValues(alpha: 0.3)
                            : focused
                            ? BobTvPalette.action.withValues(alpha: 0.15)
                            : Colors.transparent,
                        borderRadius: BorderRadius.circular(8),
                        border: focused
                            ? Border.all(color: Colors.white, width: 2.0)
                            : isMultiSelected
                            ? Border.all(color: BobTvPalette.accent, width: 1.5)
                            : isSelected
                            ? Border.all(color: BobTvPalette.accent, width: 1.5)
                            : null,
                      ),
                      child: Row(
                        children: [
                          // Multi-select checkbox
                          if (_multiSelectMode)
                            Padding(
                              padding: const EdgeInsets.only(right: 8),
                              child: Icon(
                                isMultiSelected
                                    ? Icons.check_box
                                    : Icons.check_box_outline_blank,
                                size: 20,
                                color: isMultiSelected
                                    ? BobTvPalette.accent
                                    : Colors.white38,
                              ),
                            ),
                          // Channel logo
                          ClipRRect(
                            borderRadius: BorderRadius.circular(6),
                            child: SizedBox(
                              width: 36,
                              height: 36,
                              child:
                                  channel.tvgLogo != null &&
                                      channel.tvgLogo!.isNotEmpty
                                  ? ServerImage.network(
                                      channel.tvgLogo!,
                                      fit: BoxFit.cover,
                                      errorBuilder: (_, e, s) => Container(
                                        color: BobTvPalette.raised,
                                        child: const Icon(
                                          Icons.tv,
                                          size: 18,
                                          color: Colors.white24,
                                        ),
                                      ),
                                    )
                                  : Container(
                                      color: BobTvPalette.raised,
                                      child: const Icon(
                                        Icons.tv,
                                        size: 18,
                                        color: Colors.white24,
                                      ),
                                    ),
                            ),
                          ),
                          const SizedBox(width: 10),
                          // Channel name + group + now-playing
                          Expanded(
                            child: Column(
                              crossAxisAlignment: CrossAxisAlignment.start,
                              children: [
                                Row(
                                  children: [
                                    Flexible(
                                      child: Text(
                                        _channelDisplayName(channel),
                                        style: TextStyle(
                                          color: isSelected
                                              ? Colors.white
                                              : Colors.white70,
                                          fontWeight: FontWeight.bold,
                                          fontSize: 13,
                                        ),
                                        overflow: TextOverflow.ellipsis,
                                      ),
                                    ),
                                    if (_qualityBadge(channel.name) != null)
                                      _qualityBadge(channel.name)!,
                                  ],
                                ),
                                if (_getProviderName(
                                      channel.providerId,
                                    ).isNotEmpty ||
                                    (channel.groupTitle != null &&
                                        channel.groupTitle!.isNotEmpty))
                                  Text(
                                    [
                                      if (_getProviderName(
                                        channel.providerId,
                                      ).isNotEmpty)
                                        _getProviderName(channel.providerId),
                                      if (channel.groupTitle != null &&
                                          channel.groupTitle!.isNotEmpty)
                                        channel.groupTitle!,
                                    ].join(' · '),
                                    style: const TextStyle(
                                      color: Colors.white38,
                                      fontSize: 11,
                                    ),
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                if (_shownNowPlaying(channel) != null)
                                  Text(
                                    _getChannelNowPlaying(channel)!,
                                    style: const TextStyle(
                                      color: BobTvPalette.accent,
                                      fontSize: 11,
                                    ),
                                    overflow: TextOverflow.ellipsis,
                                  )
                                else if (_epgLoading)
                                  Text(
                                    AppMessages.text(context, "Loading guide…"),
                                    style: TextStyle(
                                      color: Colors.white24,
                                      fontSize: 11,
                                      fontStyle: FontStyle.italic,
                                    ),
                                  ),
                              ],
                            ),
                          ),
                          // Favorite indicator
                          if (isFavorited)
                            const Padding(
                              padding: EdgeInsets.only(right: 4),
                              child: Icon(
                                Icons.star_rounded,
                                color: Colors.amber,
                                size: 16,
                              ),
                            ),
                          // Now-playing indicator
                          if (isSelected)
                            const Icon(
                              Icons.play_arrow_rounded,
                              color: BobTvPalette.accent,
                              size: 20,
                            ),
                        ],
                      ),
                    ),
                  ); // InkWell + return
                }, // Builder builder
              ), // Builder
            ), // Focus
          ), // GestureDetector
        ); // Material
      },
    );

    return Stack(
      children: [
        listWidget,
        Positioned(
          left: 0,
          right: 0,
          bottom: 0,
          height: 40,
          child: IgnorePointer(
            child: DecoratedBox(
              decoration: BoxDecoration(
                gradient: LinearGradient(
                  begin: Alignment.topCenter,
                  end: Alignment.bottomCenter,
                  colors: [Colors.transparent, BobTvPalette.deep],
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }

  int get _guideFailoverGroupCount => 0;

  Widget _buildGuideFailoverGroupRow(
    int foIndex,
    db.AppDatabase database,
    double hOffset,
    DateTime dayStart,
    DateTime dayEnd, {
    required int totalMinutes,
    required double totalWidth,
  }) {
    // Resolve the foIndex-th non-empty failover group
    final channelById = <String, db.Channel>{};
    for (final c in _allChannels) channelById[c.id] = c;
    var count = 0;
    late db.FailoverGroup group;
    late List<db.Channel> members;
    for (final g in _failoverGroups) {
      final memberIds = _failoverGroupMembers[g.id] ?? [];
      final resolved = memberIds
          .map((id) => channelById[id])
          .whereType<db.Channel>()
          .toList();
      if (resolved.isNotEmpty) {
        if (count == foIndex) {
          group = g;
          members = resolved;
          break;
        }
        count++;
      }
    }
    final primary = members.first;
    final isExpanded = _expandedFailoverGroups.contains(group.id);

    // Find EPG channel from any member
    db.Channel? epgMember;
    for (final m in members) {
      if (_getEpgId(m) != null) {
        epgMember = m;
        break;
      }
    }

    // Check if any member is currently playing
    final ps = ref.read(playerServiceProvider);
    final isGroupPlaying = members.any(
      (m) =>
          ps.currentChannelId == m.id ||
          (ps.currentChannelId == null && ps.currentUrl == m.streamUrl),
    );

    return Column(
      mainAxisSize: MainAxisSize.min,
      children: [
        // Main group row — same layout as regular guide row
        Focus(
          onKeyEvent: (node, event) {
            if (event is! KeyDownEvent) return KeyEventResult.ignored;
            final key = event.logicalKey;
            if (key == LogicalKeyboardKey.select ||
                key == LogicalKeyboardKey.enter ||
                key == LogicalKeyboardKey.gameButtonA) {
              _playFailoverGroup(group, members);
              return KeyEventResult.handled;
            }
            if (key == LogicalKeyboardKey.arrowRight && !isExpanded) {
              setState(() => _expandedFailoverGroups.add(group.id));
              return KeyEventResult.handled;
            }
            if (key == LogicalKeyboardKey.arrowLeft && isExpanded) {
              setState(() => _expandedFailoverGroups.remove(group.id));
              return KeyEventResult.handled;
            }
            if (key == LogicalKeyboardKey.contextMenu ||
                key == LogicalKeyboardKey.f5) {
              _showFailoverGroupActions(group);
              return KeyEventResult.handled;
            }
            return KeyEventResult.ignored;
          },
          child: Builder(
            builder: (context) {
              final focused = Focus.of(context).hasFocus;
              return GestureDetector(
                behavior: HitTestBehavior.opaque,
                onTap: () => _playFailoverGroup(group, members),
                onSecondaryTapUp: (_) => _showFailoverGroupActions(group),
                onDoubleTap: () {
                  setState(() {
                    if (isExpanded) {
                      _expandedFailoverGroups.remove(group.id);
                    } else {
                      _expandedFailoverGroups.add(group.id);
                    }
                  });
                },
                child: Container(
                  height: 48,
                  decoration: BoxDecoration(
                    color: isGroupPlaying
                        ? BobTvPalette.action.withValues(alpha: 0.2)
                        : focused
                        ? BobTvPalette.action.withValues(alpha: 0.1)
                        : null,
                    border: Border(
                      bottom: const BorderSide(
                        color: Colors.white10,
                        width: 0.5,
                      ),
                      left: BorderSide(
                        color: BobTvPalette.accent,
                        width: isGroupPlaying
                            ? 3
                            : focused
                            ? 3
                            : 2,
                      ),
                    ),
                  ),
                  child: Row(
                    children: [
                      // Fixed channel info panel
                      Container(
                        width: 200,
                        decoration: const BoxDecoration(
                          border: Border(
                            right: BorderSide(
                              color: Colors.white10,
                              width: 0.5,
                            ),
                          ),
                        ),
                        padding: const EdgeInsets.symmetric(horizontal: 4),
                        child: Row(
                          children: [
                            ClipRRect(
                              borderRadius: BorderRadius.circular(4),
                              child:
                                  primary.tvgLogo != null &&
                                      primary.tvgLogo!.isNotEmpty
                                  ? ServerImage.network(
                                      primary.tvgLogo!,
                                      width: 28,
                                      height: 28,
                                      fit: BoxFit.contain,
                                      errorBuilder: (_, __, ___) => Container(
                                        width: 28,
                                        height: 28,
                                        color: BobTvPalette.raised,
                                        child: const Icon(
                                          Icons.bolt,
                                          size: 14,
                                          color: Colors.amber,
                                        ),
                                      ),
                                    )
                                  : Container(
                                      width: 28,
                                      height: 28,
                                      color: BobTvPalette.raised,
                                      child: const Icon(
                                        Icons.bolt,
                                        size: 14,
                                        color: Colors.amber,
                                      ),
                                    ),
                            ),
                            const SizedBox(width: 4),
                            Expanded(
                              child: Column(
                                mainAxisAlignment: MainAxisAlignment.center,
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Row(
                                    children: [
                                      const Icon(
                                        Icons.bolt,
                                        size: 10,
                                        color: Colors.amber,
                                      ),
                                      const SizedBox(width: 2),
                                      Flexible(
                                        child: Text(
                                          group.name,
                                          style: const TextStyle(
                                            fontSize: 11,
                                            color: Colors.white,
                                            fontWeight: FontWeight.bold,
                                          ),
                                          maxLines: 1,
                                          overflow: TextOverflow.ellipsis,
                                        ),
                                      ),
                                    ],
                                  ),
                                  Text(
                                    AppMessages.text(context, "{0} streams", [
                                      members.length,
                                    ]),
                                    style: const TextStyle(
                                      fontSize: 9,
                                      color: Colors.white30,
                                    ),
                                    maxLines: 1,
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                ],
                              ),
                            ),
                            InkWell(
                              onTap: () {
                                setState(() {
                                  if (isExpanded) {
                                    _expandedFailoverGroups.remove(group.id);
                                  } else {
                                    _expandedFailoverGroups.add(group.id);
                                  }
                                });
                              },
                              child: Icon(
                                isExpanded
                                    ? Icons.expand_less
                                    : Icons.expand_more,
                                size: 18,
                                color: Colors.white54,
                              ),
                            ),
                          ],
                        ),
                      ),
                      // Programme blocks from EPG member
                      Expanded(
                        child: LayoutBuilder(
                          builder: (context, constraints) {
                            if (epgMember == null) {
                              return Center(
                                child: Text(
                                  AppMessages.text(context, "No EPG"),
                                  style: TextStyle(
                                    fontSize: 10,
                                    color: Colors.white24,
                                  ),
                                ),
                              );
                            }
                            return ClipRect(
                              child: OverflowBox(
                                alignment: Alignment.centerLeft,
                                maxWidth: totalWidth,
                                child: Transform.translate(
                                  offset: Offset(-hOffset, 0),
                                  child: _buildGuideRowProgrammes(
                                    epgMember!,
                                    database,
                                    dayStart,
                                    dayEnd,
                                    totalMinutes: totalMinutes,
                                    totalWidth: totalWidth,
                                  ),
                                ),
                              ),
                            );
                          },
                        ),
                      ),
                    ],
                  ),
                ),
              );
            },
          ),
        ),
        // Expanded member rows
        if (isExpanded)
          ...members.asMap().entries.map((entry) {
            final idx = entry.key;
            final ch = entry.value;
            final ps = ref.read(playerServiceProvider);
            final isPlaying =
                ps.currentChannelId == ch.id ||
                (ps.currentChannelId == null && ps.currentUrl == ch.streamUrl);
            return Focus(
              onKeyEvent: (node, event) {
                if (event is! KeyDownEvent) return KeyEventResult.ignored;
                final key = event.logicalKey;
                if (key == LogicalKeyboardKey.select ||
                    key == LogicalKeyboardKey.enter ||
                    key == LogicalKeyboardKey.gameButtonA) {
                  _playFailoverGroup(group, members, playChannel: ch);
                  return KeyEventResult.handled;
                }
                if (key == LogicalKeyboardKey.contextMenu ||
                    key == LogicalKeyboardKey.f5) {
                  _showMemberActions(group, ch);
                  return KeyEventResult.handled;
                }
                return KeyEventResult.ignored;
              },
              child: Builder(
                builder: (context) {
                  final focused = Focus.of(context).hasFocus;
                  return GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTap: () =>
                        _playFailoverGroup(group, members, playChannel: ch),
                    onSecondaryTapUp: (_) => _showMemberActions(group, ch),
                    child: Container(
                      height: 36,
                      decoration: BoxDecoration(
                        color: isPlaying
                            ? BobTvPalette.action.withValues(alpha: 0.2)
                            : focused
                            ? BobTvPalette.action.withValues(alpha: 0.1)
                            : const Color(0xFF0D1117),
                        border: const Border(
                          bottom: BorderSide(color: Colors.white10, width: 0.5),
                        ),
                      ),
                      padding: const EdgeInsets.only(left: 24),
                      child: Row(
                        children: [
                          Text(
                            '#${idx + 1}',
                            style: const TextStyle(
                              color: Colors.white24,
                              fontSize: 10,
                            ),
                          ),
                          const SizedBox(width: 6),
                          ClipRRect(
                            borderRadius: BorderRadius.circular(3),
                            child: SizedBox(
                              width: 22,
                              height: 22,
                              child:
                                  ch.tvgLogo != null && ch.tvgLogo!.isNotEmpty
                                  ? ServerImage.network(
                                      ch.tvgLogo!,
                                      fit: BoxFit.contain,
                                      errorBuilder: (_, __, ___) => const Icon(
                                        Icons.tv,
                                        size: 12,
                                        color: Colors.white24,
                                      ),
                                    )
                                  : const Icon(
                                      Icons.tv,
                                      size: 12,
                                      color: Colors.white24,
                                    ),
                            ),
                          ),
                          const SizedBox(width: 6),
                          Expanded(
                            child: Text(
                              _channelDisplayName(ch),
                              style: TextStyle(
                                color: isPlaying
                                    ? Colors.white
                                    : Colors.white54,
                                fontSize: 10,
                                fontWeight: isPlaying
                                    ? FontWeight.bold
                                    : FontWeight.normal,
                              ),
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                            ),
                          ),
                          if (isPlaying)
                            const Icon(
                              Icons.play_arrow_rounded,
                              color: BobTvPalette.accent,
                              size: 14,
                            ),
                          Text(
                            _getProviderName(ch.providerId),
                            style: const TextStyle(
                              color: Colors.white24,
                              fontSize: 9,
                            ),
                          ),
                          const SizedBox(width: 8),
                        ],
                      ),
                    ),
                  );
                },
              ),
            );
          }),
      ],
    );
  }

  Widget _buildMultiSelectBar() {
    return FocusTraversalGroup(
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 10),
        decoration: BoxDecoration(
          color: BobTvPalette.panel,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: BobTvPalette.accent, width: 1),
          boxShadow: [BoxShadow(color: Colors.black54, blurRadius: 8)],
        ),
        child: Row(
          children: [
            Text(
              AppMessages.text(context, "{0} selected", [
                _multiSelectedChannelIds.length,
              ]),
              style: const TextStyle(color: Colors.white70, fontSize: 13),
            ),
            const Spacer(),
            Focus(
              child: Builder(
                builder: (ctx) {
                  final focused = Focus.of(ctx).hasFocus;
                  return TextButton(
                    style: focused
                        ? TextButton.styleFrom(
                            side: const BorderSide(
                              color: BobTvPalette.accent,
                              width: 2,
                            ),
                          )
                        : null,
                    onPressed: () => setState(() {
                      _multiSelectMode = false;
                      _multiSelectedChannelIds.clear();
                    }),
                    child: Text(AppMessages.text(context, "Cancel")),
                  );
                },
              ),
            ),
            const SizedBox(width: 8),
            if (_failoverGroups.isNotEmpty)
              Focus(
                child: Builder(
                  builder: (ctx) {
                    final focused = Focus.of(ctx).hasFocus;
                    return FilledButton.icon(
                      onPressed: _multiSelectedChannelIds.isNotEmpty
                          ? _addToExistingFailoverGroup
                          : null,
                      icon: const Icon(Icons.add, size: 16),
                      label: Text(
                        AppMessages.text(context, "Add to Smart Channel"),
                      ),
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFF2D3436),
                        side: focused
                            ? const BorderSide(color: Colors.white, width: 2)
                            : null,
                      ),
                    );
                  },
                ),
              ),
            if (_failoverGroups.isNotEmpty) const SizedBox(width: 8),
            Focus(
              autofocus: Platform.isAndroid,
              child: Builder(
                builder: (ctx) {
                  final focused = Focus.of(ctx).hasFocus;
                  return FilledButton.icon(
                    onPressed: _multiSelectedChannelIds.length >= 2
                        ? _createFailoverGroupFromSelection
                        : null,
                    icon: const Icon(Icons.bolt, size: 16),
                    label: Text(AppMessages.text(context, "New Smart Channel")),
                    style: FilledButton.styleFrom(
                      backgroundColor: BobTvPalette.accent,
                      foregroundColor: BobTvPalette.onAccent,
                      side: focused
                          ? const BorderSide(color: Colors.white, width: 2)
                          : null,
                    ),
                  );
                },
              ),
            ),
          ],
        ),
      ),
    );
  }

  // ---------------------------------------------------------------------------
  // Failover group creation from multi-select
  // ---------------------------------------------------------------------------

  Future<void> _createFailoverGroupFromSelection() async {
    if (_multiSelectedChannelIds.length < 2) return;
    final controller = TextEditingController();
    // Pre-fill with the first selected channel's name
    final firstChannel = _allChannels
        .where((c) => _multiSelectedChannelIds.contains(c.id))
        .firstOrNull;
    if (firstChannel != null) {
      controller.text = _channelDisplayName(firstChannel);
    }
    final name = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: BobTvPalette.panel,
        title: Text(
          AppMessages.text(context, "Create Smart Channel"),
          style: TextStyle(color: Colors.white),
        ),
        content: SizedBox(
          width: 300,
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: [
              Text(
                AppMessages.text(
                  context,
                  "{0} channels selected. Streams will auto-switch when buffering is detected.",
                  [_multiSelectedChannelIds.length],
                ),
                style: const TextStyle(color: Colors.white54, fontSize: 12),
              ),
              const SizedBox(height: 12),
              TextFormField(
                controller: controller,
                autofocus: true,
                style: const TextStyle(color: Colors.white),
                decoration: InputDecoration(
                  labelText: AppMessages.text(context, "Group Name"),
                  hintText: AppMessages.text(context, "e.g. ESPN Smart"),
                  hintStyle: TextStyle(color: Colors.white24),
                ),
                onFieldSubmitted: (v) => Navigator.pop(ctx, v.trim()),
              ),
            ],
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: Text(AppMessages.text(context, "Cancel")),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, controller.text.trim()),
            child: Text(AppMessages.text(context, "Create")),
          ),
        ],
      ),
    );
    // Dispose after the dialog exit animation completes to avoid
    // "TextEditingController used after being disposed" errors.
    WidgetsBinding.instance.addPostFrameCallback((_) => controller.dispose());
    if (name == null || name.isEmpty || !mounted) return;

    final database = ref.read(databaseProvider);
    final group = await database.createFailoverGroup(name);
    // Preserve selection order as priority
    final orderedIds = _filteredChannels
        .where((c) => _multiSelectedChannelIds.contains(c.id))
        .map((c) => c.id)
        .toList();
    await database.addChannelsToFailoverGroup(group.id, orderedIds);

    setState(() {
      _multiSelectMode = false;
      _multiSelectedChannelIds.clear();
    });
    await _reloadFailoverGroups();

    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            AppMessages.text(
              context,
              "Smart channel \"{0}\" created with {1} streams",
              [name, orderedIds.length],
            ),
          ),
          duration: const Duration(seconds: 3),
          behavior: SnackBarBehavior.floating,
          width: 350,
        ),
      );
    }
  }

  Future<void> _addToExistingFailoverGroup() async {
    if (_multiSelectedChannelIds.isEmpty) return;
    final selected = await showModalBottomSheet<db.FailoverGroup>(
      context: context,
      backgroundColor: BobTvPalette.panel,
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            Padding(
              padding: EdgeInsets.all(16),
              child: Text(
                AppMessages.text(context, "Add to Smart Channel"),
                style: TextStyle(
                  color: Colors.white,
                  fontWeight: FontWeight.bold,
                  fontSize: 16,
                ),
              ),
            ),
            ..._failoverGroups.map((g) {
              final count = _failoverGroupMembers[g.id]?.length ?? 0;
              return ListTile(
                leading: const Icon(Icons.bolt, color: Colors.amber),
                title: Text(
                  g.name,
                  style: const TextStyle(color: Colors.white),
                ),
                subtitle: Text(
                  AppMessages.text(context, "{0} channels", [count]),
                  style: const TextStyle(color: Colors.white38, fontSize: 12),
                ),
                onTap: () => Navigator.pop(ctx, g),
              );
            }),
            const SizedBox(height: 8),
          ],
        ),
      ),
    );
    if (selected == null || !mounted) return;

    final database = ref.read(databaseProvider);
    final existing = _failoverGroupMembers[selected.id] ?? [];
    final newIds = _filteredChannels
        .where(
          (c) =>
              _multiSelectedChannelIds.contains(c.id) &&
              !existing.contains(c.id),
        )
        .map((c) => c.id)
        .toList();
    if (newIds.isEmpty) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(
            content: Text(
              AppMessages.text(
                context,
                "All selected streams are already in this smart channel",
              ),
            ),
            duration: Duration(seconds: 2),
            behavior: SnackBarBehavior.floating,
            width: 350,
          ),
        );
      }
      return;
    }
    await database.addChannelsToFailoverGroup(selected.id, newIds);

    setState(() {
      _multiSelectMode = false;
      _multiSelectedChannelIds.clear();
    });
    await _reloadFailoverGroups();

    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            AppMessages.text(context, "Added {0} stream{1} to \"{2}\"", [
              newIds.length,
              newIds.length == 1 ? '' : 's',
              selected.name,
            ]),
          ),
          duration: const Duration(seconds: 3),
          behavior: SnackBarBehavior.floating,
          width: 350,
        ),
      );
    }
  }

  Widget _buildFailoverGroupRow(
    db.FailoverGroup group,
    List<db.Channel> members,
  ) {
    final isExpanded = _expandedFailoverGroups.contains(group.id);
    // Use first member for logo and EPG
    final primary = members.isNotEmpty ? members.first : null;
    String? epgText;
    for (final m in members) {
      epgText = _shownNowPlaying(m);
      if (epgText != null) break;
    }
    // Check if any member of this group is currently playing
    final ps = ref.read(playerServiceProvider);
    final isPlaying = members.any(
      (m) =>
          ps.currentChannelId == m.id ||
          (ps.currentChannelId == null && ps.currentUrl == m.streamUrl),
    );
    return Column(
      children: [
        Focus(
          onKeyEvent: (node, event) {
            if (event is! KeyDownEvent) return KeyEventResult.ignored;
            final key = event.logicalKey;
            // CENTER/SELECT → play the Smart Channel
            if (key == LogicalKeyboardKey.select ||
                key == LogicalKeyboardKey.enter ||
                key == LogicalKeyboardKey.gameButtonA) {
              if (!_multiSelectMode && members.isNotEmpty) {
                _playFailoverGroup(group, members);
              }
              return KeyEventResult.handled;
            }
            // RIGHT → expand, LEFT → collapse/focus sidebar
            if (key == LogicalKeyboardKey.arrowRight && !isExpanded) {
              setState(() => _expandedFailoverGroups.add(group.id));
              return KeyEventResult.handled;
            }
            if (key == LogicalKeyboardKey.arrowLeft) {
              if (isExpanded) {
                setState(() => _expandedFailoverGroups.remove(group.id));
                return KeyEventResult.handled;
              }
              _sidebarAllItemFocusNode.requestFocus();
              return KeyEventResult.handled;
            }
            // MENU / long-press context → show group actions
            if (key == LogicalKeyboardKey.contextMenu ||
                key == LogicalKeyboardKey.f5) {
              _showFailoverGroupActions(group);
              return KeyEventResult.handled;
            }
            return KeyEventResult.ignored;
          },
          child: Builder(
            builder: (context) {
              final focused = Focus.of(context).hasFocus;
              return InkWell(
                onTap: () {
                  if (_multiSelectMode) return;
                  if (members.isNotEmpty) _playFailoverGroup(group, members);
                },
                onSecondaryTap: () => _showFailoverGroupActions(group),
                onDoubleTap: () {
                  setState(() {
                    if (isExpanded) {
                      _expandedFailoverGroups.remove(group.id);
                    } else {
                      _expandedFailoverGroups.add(group.id);
                    }
                  });
                },
                borderRadius: BorderRadius.circular(8),
                child: Container(
                  padding: const EdgeInsets.symmetric(
                    horizontal: 10,
                    vertical: 8,
                  ),
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(8),
                    color: isPlaying
                        ? BobTvPalette.action.withValues(alpha: 0.25)
                        : focused
                        ? BobTvPalette.action.withValues(alpha: 0.15)
                        : null,
                    border: Border.all(
                      color: isPlaying
                          ? BobTvPalette.accent
                          : focused
                          ? BobTvPalette.action.withValues(alpha: 0.7)
                          : BobTvPalette.action.withValues(alpha: 0.3),
                    ),
                  ),
                  child: Row(
                    children: [
                      // Channel logo from primary member
                      ClipRRect(
                        borderRadius: BorderRadius.circular(6),
                        child: SizedBox(
                          width: 36,
                          height: 36,
                          child:
                              primary?.tvgLogo != null &&
                                  primary!.tvgLogo!.isNotEmpty
                              ? ServerImage.network(
                                  primary.tvgLogo!,
                                  fit: BoxFit.cover,
                                  errorBuilder: (_, __, ___) => Container(
                                    color: BobTvPalette.raised,
                                    child: const Icon(
                                      Icons.bolt,
                                      size: 18,
                                      color: Colors.amber,
                                    ),
                                  ),
                                )
                              : Container(
                                  color: BobTvPalette.raised,
                                  child: const Icon(
                                    Icons.bolt,
                                    size: 18,
                                    color: Colors.amber,
                                  ),
                                ),
                        ),
                      ),
                      const SizedBox(width: 10),
                      // Name + EPG
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: [
                            Row(
                              children: [
                                const Icon(
                                  Icons.bolt,
                                  size: 12,
                                  color: Colors.amber,
                                ),
                                const SizedBox(width: 4),
                                Flexible(
                                  child: Text(
                                    group.name,
                                    style: const TextStyle(
                                      color: Colors.white,
                                      fontWeight: FontWeight.bold,
                                      fontSize: 13,
                                    ),
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                ),
                              ],
                            ),
                            Text(
                              AppMessages.text(
                                context,
                                "{0} streams · smart channel",
                                [members.length],
                              ),
                              style: const TextStyle(
                                color: Colors.white38,
                                fontSize: 11,
                              ),
                              overflow: TextOverflow.ellipsis,
                            ),
                            if (epgText != null)
                              Text(
                                epgText,
                                style: const TextStyle(
                                  color: BobTvPalette.accent,
                                  fontSize: 11,
                                ),
                                overflow: TextOverflow.ellipsis,
                              )
                            else if (_epgLoading)
                              Text(
                                AppMessages.text(context, "Loading guide…"),
                                style: TextStyle(
                                  color: Colors.white24,
                                  fontSize: 11,
                                  fontStyle: FontStyle.italic,
                                ),
                              ),
                          ],
                        ),
                      ),
                      // Expand/collapse chevron
                      InkWell(
                        onTap: () {
                          setState(() {
                            if (isExpanded) {
                              _expandedFailoverGroups.remove(group.id);
                            } else {
                              _expandedFailoverGroups.add(group.id);
                            }
                          });
                        },
                        child: Icon(
                          isExpanded ? Icons.expand_less : Icons.expand_more,
                          size: 20,
                          color: Colors.white54,
                        ),
                      ),
                    ],
                  ),
                ),
              );
            },
          ),
        ),
        if (isExpanded)
          ...members.asMap().entries.map((entry) {
            final idx = entry.key;
            final ch = entry.value;
            final ps = ref.read(playerServiceProvider);
            final isPlaying =
                ps.currentChannelId == ch.id ||
                (ps.currentChannelId == null && ps.currentUrl == ch.streamUrl);
            return Padding(
              padding: const EdgeInsets.only(left: 32),
              child: Focus(
                onKeyEvent: (node, event) {
                  if (event is! KeyDownEvent) return KeyEventResult.ignored;
                  final key = event.logicalKey;
                  if (key == LogicalKeyboardKey.select ||
                      key == LogicalKeyboardKey.enter ||
                      key == LogicalKeyboardKey.gameButtonA) {
                    _playFailoverGroup(group, members, playChannel: ch);
                    return KeyEventResult.handled;
                  }
                  if (key == LogicalKeyboardKey.arrowLeft) {
                    _sidebarAllItemFocusNode.requestFocus();
                    return KeyEventResult.handled;
                  }
                  if (key == LogicalKeyboardKey.contextMenu ||
                      key == LogicalKeyboardKey.f5) {
                    _showMemberActions(group, ch);
                    return KeyEventResult.handled;
                  }
                  return KeyEventResult.ignored;
                },
                child: Builder(
                  builder: (context) {
                    final focused = Focus.of(context).hasFocus;
                    return InkWell(
                      onTap: () {
                        _playFailoverGroup(group, members, playChannel: ch);
                      },
                      onSecondaryTap: () => _showMemberActions(group, ch),
                      child: Container(
                        padding: const EdgeInsets.symmetric(
                          horizontal: 8,
                          vertical: 5,
                        ),
                        decoration: BoxDecoration(
                          color: isPlaying
                              ? BobTvPalette.action.withValues(alpha: 0.2)
                              : focused
                              ? BobTvPalette.action.withValues(alpha: 0.1)
                              : null,
                          borderRadius: BorderRadius.circular(6),
                          border: focused
                              ? Border.all(
                                  color: BobTvPalette.action.withValues(
                                    alpha: 0.5,
                                  ),
                                )
                              : null,
                        ),
                        child: Row(
                          children: [
                            Text(
                              '#${idx + 1}',
                              style: const TextStyle(
                                color: Colors.white24,
                                fontSize: 11,
                              ),
                            ),
                            const SizedBox(width: 8),
                            ClipRRect(
                              borderRadius: BorderRadius.circular(4),
                              child: SizedBox(
                                width: 24,
                                height: 24,
                                child:
                                    ch.tvgLogo != null && ch.tvgLogo!.isNotEmpty
                                    ? ServerImage.network(
                                        ch.tvgLogo!,
                                        fit: BoxFit.cover,
                                        errorBuilder: (_, __, ___) =>
                                            const Icon(
                                              Icons.tv,
                                              size: 14,
                                              color: Colors.white24,
                                            ),
                                      )
                                    : const Icon(
                                        Icons.tv,
                                        size: 14,
                                        color: Colors.white24,
                                      ),
                              ),
                            ),
                            const SizedBox(width: 8),
                            Expanded(
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.start,
                                children: [
                                  Text(
                                    _channelDisplayName(ch),
                                    style: TextStyle(
                                      color: isPlaying
                                          ? Colors.white
                                          : Colors.white60,
                                      fontSize: 12,
                                      fontWeight: isPlaying
                                          ? FontWeight.bold
                                          : FontWeight.normal,
                                    ),
                                    overflow: TextOverflow.ellipsis,
                                  ),
                                  if (_getProviderName(
                                    ch.providerId,
                                  ).isNotEmpty)
                                    Text(
                                      _getProviderName(ch.providerId),
                                      style: const TextStyle(
                                        color: Colors.white24,
                                        fontSize: 10,
                                      ),
                                      overflow: TextOverflow.ellipsis,
                                    ),
                                ],
                              ),
                            ),
                            if (isPlaying)
                              const Icon(
                                Icons.play_arrow_rounded,
                                color: BobTvPalette.accent,
                                size: 16,
                              ),
                          ],
                        ),
                      ),
                    );
                  },
                ),
              ),
            );
          }),
      ],
    );
  }

  /// Reload failover group state from DB and update UI immediately.
  Future<void> _reloadFailoverGroups() async {
    final database = ref.read(databaseProvider);
    final foGroups = await database.getAllFailoverGroups();
    final foGroupMembers = <int, List<String>>{};
    for (final g in foGroups) {
      final members = await database.getFailoverGroupMembers(g.id);
      foGroupMembers[g.id] = members.map((m) => m.channelId).toList();
    }
    final foGroupIndex = await database.getFailoverGroupIndex();
    if (!mounted) return;
    setState(() {
      _failoverGroups = foGroups;
      _failoverGroupMembers = foGroupMembers;
      _failoverGroupIndex = foGroupIndex;
      _applyFilters(); // Re-filter to hide/unhide grouped channels
    });
  }

  void _playFailoverGroup(
    db.FailoverGroup group,
    List<db.Channel> members, {
    db.Channel? playChannel,
  }) {
    if (members.isEmpty) return;
    final target = playChannel ?? members.first;

    final playerService = ref.read(playerServiceProvider);
    // Other members are failover alternatives
    final altUrls = members
        .where((c) => c.id != target.id && _hasCompatibleQuality(target, c))
        .map((c) => c.streamUrl)
        .toList();

    playerService.play(
      target.streamUrl,
      channelId: target.id,
      epgChannelId: _getEpgId(target),
      tvgId: target.tvgId,
      channelName: target.name,
      vanityName: _vanityNames[target.id],
      originalName: target.tvgName,
      failoverGroupUrls: altUrls,
      allowAudioOnly: _allowsAudioOnly(target),
    );

    // Always update preview — grouped channels are filtered out of
    // _filteredChannels so indexWhere returns -1; update state regardless.
    // Clear _selectedIndex so no individual channel row stays highlighted.
    setState(() {
      _selectedIndex = -1;
      _previewChannel = target;
    });
    _showInfoOverlay(target, _selectedIndex);
    _saveSession();
  }

  void _showMemberActions(db.FailoverGroup group, db.Channel channel) {
    showModalBottomSheet(
      context: context,
      backgroundColor: BobTvPalette.panel,
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            ListTile(
              leading: const Icon(
                Icons.play_circle_outline,
                color: Colors.white70,
              ),
              title: Text(
                AppMessages.text(context, "Play {0}", [
                  _channelDisplayName(channel),
                ]),
                style: const TextStyle(color: Colors.white),
              ),
              onTap: () {
                Navigator.pop(ctx);
                final globalIdx = _filteredChannels.indexWhere(
                  (c) => c.id == channel.id,
                );
                if (globalIdx >= 0) _selectChannel(globalIdx);
              },
            ),
            ListTile(
              leading: const Icon(
                Icons.remove_circle_outline,
                color: Colors.orangeAccent,
              ),
              title: Text(
                AppMessages.text(context, "Remove from Smart Channel"),
                style: TextStyle(color: Colors.orangeAccent),
              ),
              onTap: () async {
                Navigator.pop(ctx);
                final database = ref.read(databaseProvider);
                await database.removeChannelFromFailoverGroup(
                  group.id,
                  channel.id,
                );
                await _reloadFailoverGroups();
                if (mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    SnackBar(
                      content: Text(
                        AppMessages.text(
                          context,
                          "Removed \"{0}\" from \"{1}\"",
                          [_channelDisplayName(channel), group.name],
                        ),
                      ),
                      duration: const Duration(seconds: 2),
                      behavior: SnackBarBehavior.floating,
                      width: 350,
                    ),
                  );
                }
              },
            ),
          ],
        ),
      ),
    );
  }

  void _showFailoverGroupActions(db.FailoverGroup group) {
    showModalBottomSheet(
      context: context,
      backgroundColor: BobTvPalette.panel,
      builder: (ctx) => SafeArea(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: [
            ListTile(
              leading: const Icon(
                Icons.play_circle_outline,
                color: Colors.white70,
              ),
              title: Text(
                AppMessages.text(context, "Play Smart Channel"),
                style: TextStyle(color: Colors.white),
              ),
              onTap: () {
                Navigator.pop(ctx);
                final members = (_failoverGroupMembers[group.id] ?? [])
                    .map(
                      (id) => _allChannels.where((c) => c.id == id).firstOrNull,
                    )
                    .whereType<db.Channel>()
                    .toList();
                _playFailoverGroup(group, members);
              },
            ),
            ListTile(
              leading: const Icon(Icons.edit, color: Colors.white70),
              title: Text(
                AppMessages.text(context, "Rename"),
                style: TextStyle(color: Colors.white),
              ),
              onTap: () async {
                Navigator.pop(ctx);
                final controller = TextEditingController(text: group.name);
                final newName = await showDialog<String>(
                  context: context,
                  builder: (ctx) => AlertDialog(
                    backgroundColor: BobTvPalette.panel,
                    title: Text(
                      AppMessages.text(context, "Rename Smart Channel"),
                      style: TextStyle(color: Colors.white),
                    ),
                    content: TextFormField(
                      controller: controller,
                      autofocus: true,
                      style: const TextStyle(color: Colors.white),
                      onFieldSubmitted: (v) => Navigator.pop(ctx, v.trim()),
                    ),
                    actions: [
                      TextButton(
                        onPressed: () => Navigator.pop(ctx),
                        child: Text(AppMessages.text(context, "Cancel")),
                      ),
                      FilledButton(
                        onPressed: () =>
                            Navigator.pop(ctx, controller.text.trim()),
                        child: Text(AppMessages.text(context, "Rename")),
                      ),
                    ],
                  ),
                );
                WidgetsBinding.instance.addPostFrameCallback(
                  (_) => controller.dispose(),
                );
                if (newName != null && newName.isNotEmpty && mounted) {
                  final database = ref.read(databaseProvider);
                  await database.renameFailoverGroup(group.id, newName);
                  _reloadFailoverGroups();
                }
              },
            ),
            ListTile(
              leading: const Icon(
                Icons.delete_outline,
                color: Colors.redAccent,
              ),
              title: Text(
                AppMessages.text(context, "Delete Smart Channel"),
                style: TextStyle(color: Colors.redAccent),
              ),
              onTap: () async {
                Navigator.pop(ctx);
                final confirm = await showDialog<bool>(
                  context: context,
                  builder: (ctx) => AlertDialog(
                    backgroundColor: BobTvPalette.panel,
                    title: Text(
                      AppMessages.text(context, "Delete Smart Channel?"),
                      style: TextStyle(color: Colors.white),
                    ),
                    content: Text(
                      AppMessages.text(
                        context,
                        "Delete \"{0}\"? The individual streams will be kept.",
                        [group.name],
                      ),
                      style: const TextStyle(color: Colors.white70),
                    ),
                    actions: [
                      TextButton(
                        onPressed: () => Navigator.pop(ctx, false),
                        child: Text(AppMessages.text(context, "Cancel")),
                      ),
                      FilledButton(
                        onPressed: () => Navigator.pop(ctx, true),
                        style: FilledButton.styleFrom(
                          backgroundColor: Colors.redAccent,
                        ),
                        child: Text(AppMessages.text(context, "Delete")),
                      ),
                    ],
                  ),
                );
                if (confirm == true && mounted) {
                  final database = ref.read(databaseProvider);
                  await database.deleteFailoverGroup(group.id);
                  _reloadFailoverGroups();
                }
              },
            ),
          ],
        ),
      ),
    );
  }

  // ---------------------------------------------------------------------------
  // Favorite list interactions
  // ---------------------------------------------------------------------------

  /// Bottom sheet to add/remove a channel from favorite lists.
  Future<void> _renameChannel(db.Channel channel) async {
    final currentVanity = _vanityNames[channel.id];
    final controller = TextEditingController(
      text: currentVanity ?? channel.name,
    );
    final result = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(AppMessages.text(context, "Set Display Name")),
        content: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: [
            Text(
              AppMessages.text(context, "Original: {0}", [
                channel.tvgName ?? channel.name,
              ]),
              style: const TextStyle(fontSize: 12, color: Colors.white54),
            ),
            const SizedBox(height: 12),
            TextFormField(
              controller: controller,
              autofocus: true,
              decoration: InputDecoration(
                labelText: AppMessages.text(context, "Display Name"),
              ),
            ),
          ],
        ),
        actions: [
          if (currentVanity != null)
            TextButton(
              onPressed: () => Navigator.pop(ctx, '\x00RESET'),
              child: Text(AppMessages.text(context, "Reset to Original")),
            ),
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: Text(AppMessages.text(context, "Cancel")),
          ),
          FilledButton(
            onPressed: () => Navigator.pop(ctx, controller.text.trim()),
            child: Text(AppMessages.text(context, "Save")),
          ),
        ],
      ),
    );
    WidgetsBinding.instance.addPostFrameCallback((_) => controller.dispose());
    if (result == null) return;

    if (result == '\x00RESET') {
      // Remove vanity name — revert to original
      _vanityNames.remove(channel.id);
    } else if (result.isNotEmpty && result != channel.name) {
      _vanityNames[channel.id] = result;
    } else {
      return;
    }

    // Persist vanity names
    final prefs = await SharedPreferences.getInstance();
    await prefs.setString('channel_vanity_names', jsonEncode(_vanityNames));

    if (!mounted) return;
    setState(() {
      _rebuildAutomaticChannelIndex();
      _applyFilters();
    });
  }

  /// Show inline EPG mapping dialog for a single channel.
  Future<void> _showInlineEpgMapping(db.Channel channel) async {
    final database = ref.read(databaseProvider);
    // Load all EPG channels from all enabled sources
    final sources = await database.getAllEpgSources();
    final candidates = <_EpgCandidate>[];
    for (final src in sources) {
      if (!src.enabled) continue;
      final chs = await database.getEpgChannelsForSource(src.id);
      for (final ch in chs) {
        candidates.add(
          _EpgCandidate(ch.channelId, ch.displayName, src.id, src.name),
        );
      }
    }

    if (!mounted) return;
    final searchCtrl = TextEditingController();
    final result = await showDialog<_EpgCandidate>(
      context: context,
      builder: (ctx) => StatefulBuilder(
        builder: (ctx, setDialogState) {
          final query = searchCtrl.text.toLowerCase();
          final filtered = query.isEmpty
              ? candidates
              : candidates
                    .where(
                      (c) =>
                          c.displayName.toLowerCase().contains(query) ||
                          c.channelId.toLowerCase().contains(query),
                    )
                    .toList();
          return AlertDialog(
            title: Text(AppMessages.text(context, "Map: {0}", [channel.name])),
            content: SizedBox(
              width: 400,
              height: 400,
              child: Column(
                children: [
                  TextField(
                    controller: searchCtrl,
                    autofocus: true,
                    decoration: InputDecoration(
                      hintText: AppMessages.text(
                        context,
                        "Search EPG channels...",
                      ),
                      prefixIcon: Icon(Icons.search),
                      isDense: true,
                    ),
                    onChanged: (_) => setDialogState(() {}),
                  ),
                  const SizedBox(height: 8),
                  Text(
                    AppMessages.text(context, "{0} EPG channels", [
                      filtered.length,
                    ]),
                    style: const TextStyle(fontSize: 12, color: Colors.white54),
                  ),
                  const SizedBox(height: 4),
                  Expanded(
                    child: ListView.builder(
                      itemCount: filtered.length,
                      itemBuilder: (_, i) {
                        final c = filtered[i];
                        return ListTile(
                          dense: true,
                          title: Text(c.displayName),
                          subtitle: Text(
                            '${c.channelId} • ${c.sourceName}',
                            style: const TextStyle(fontSize: 10),
                          ),
                          onTap: () => Navigator.pop(ctx, c),
                        );
                      },
                    ),
                  ),
                ],
              ),
            ),
            actions: [
              TextButton(
                onPressed: () => Navigator.pop(ctx),
                child: Text(AppMessages.text(context, "Cancel")),
              ),
            ],
          );
        },
      ),
    );
    searchCtrl.dispose();

    if (result != null && mounted) {
      await database.upsertMapping(
        db.EpgMappingsCompanion.insert(
          channelId: channel.id,
          providerId: channel.providerId,
          epgChannelId: result.channelId,
          epgSourceId: result.sourceId,
          confidence: const Value(1.0),
          source: const Value('manual'),
          locked: const Value(true),
        ),
      );
      await _loadChannels(); // Refresh to pick up new mapping
    }
  }

  /// Show dialog to set EPG timeshift for a channel.
  Future<void> _showTimeshiftDialog(db.Channel channel) async {
    final current = _epgTimeshifts[channel.id] ?? 0;
    final result = await showDialog<int>(
      context: context,
      builder: (ctx) {
        int selected = current;
        return StatefulBuilder(
          builder: (ctx, setDialogState) => AlertDialog(
            title: Text(AppMessages.text(context, "Timeshift EPG")),
            content: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Text(
                  channel.name,
                  style: const TextStyle(fontWeight: FontWeight.bold),
                ),
                const SizedBox(height: 12),
                Text(
                  AppMessages.text(context, "Shift programme times by:"),
                  style: TextStyle(fontSize: 13),
                ),
                const SizedBox(height: 8),
                Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: [
                    IconButton(
                      onPressed: () => setDialogState(() => selected--),
                      icon: const Icon(Icons.remove_circle_outline),
                    ),
                    Text(
                      AppMessages.text(context, "{0}{1}h", [
                        selected > 0 ? '+' : '',
                        selected,
                      ]),
                      style: const TextStyle(
                        fontSize: 20,
                        fontWeight: FontWeight.bold,
                      ),
                    ),
                    IconButton(
                      onPressed: () => setDialogState(() => selected++),
                      icon: const Icon(Icons.add_circle_outline),
                    ),
                  ],
                ),
                const SizedBox(height: 4),
                Text(
                  selected == 0
                      ? AppMessages.text(context, "No shift")
                      : AppMessages.text(
                          context,
                          "Programmes shifted {0} {1}h",
                          [selected > 0 ? 'forward' : 'back', selected.abs()],
                        ),
                  style: const TextStyle(color: Colors.white54, fontSize: 12),
                ),
              ],
            ),
            actions: [
              if (current != 0)
                TextButton(
                  onPressed: () => Navigator.pop(ctx, 0),
                  child: Text(AppMessages.text(context, "Reset")),
                ),
              TextButton(
                onPressed: () => Navigator.pop(ctx),
                child: Text(AppMessages.text(context, "Cancel")),
              ),
              FilledButton(
                onPressed: () => Navigator.pop(ctx, selected),
                child: Text(AppMessages.text(context, "Apply")),
              ),
            ],
          ),
        );
      },
    );
    if (result != null && result != current) {
      setState(() {
        if (result == 0) {
          _epgTimeshifts.remove(channel.id);
        } else {
          _epgTimeshifts[channel.id] = result;
        }
      });
      // Persist timeshifts
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(_kEpgTimeshifts, jsonEncode(_epgTimeshifts));
      _refreshNowPlaying();
    }
  }

  Future<void> _showFavoriteListSheet(db.Channel channel) =>
      showChannelFavoriteListSheet(
        context: context,
        database: ref.read(databaseProvider),
        channelId: channel.id,
        channelName: channel.name,
        createListName: _showCreateListDialog,
        onChanged: _refreshFavoriteState,
      );

  /// Dialog to create a new favorite list — returns the name or null.
  Future<String?> _showCreateListDialog() async {
    final controller = TextEditingController();
    return showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: BobTvPalette.raised,
        title: Text(
          AppMessages.text(context, "New Favorite List"),
          style: TextStyle(color: Colors.white),
        ),
        content: TextField(
          controller: controller,
          autofocus: true,
          style: const TextStyle(color: Colors.white),
          decoration: InputDecoration(
            hintText: AppMessages.text(context, "e.g. Sports, News, Kids"),
            hintStyle: const TextStyle(color: Colors.white38),
            filled: true,
            fillColor: Colors.white12,
            border: OutlineInputBorder(
              borderRadius: BorderRadius.circular(8),
              borderSide: BorderSide.none,
            ),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: Text(
              AppMessages.text(context, "Cancel"),
              style: TextStyle(color: Colors.white54),
            ),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, controller.text.trim()),
            child: Text(
              AppMessages.text(context, "Create"),
              style: TextStyle(color: Colors.cyanAccent),
            ),
          ),
        ],
      ),
    );
  }

  /// Dialog to manage (create/rename/delete) favorite lists.
  Future<void> _showManageFavoritesDialog() async {
    final database = ref.read(databaseProvider);
    var lists = List<db.FavoriteList>.from(_favoriteLists);

    await showDialog<void>(
      context: context,
      builder: (ctx) {
        return StatefulBuilder(
          builder: (ctx, setDialogState) {
            return AlertDialog(
              backgroundColor: BobTvPalette.raised,
              title: Row(
                children: [
                  const Icon(Icons.star_rounded, color: Colors.amber, size: 22),
                  const SizedBox(width: 8),
                  Expanded(
                    child: Text(
                      AppMessages.text(context, "Manage Favorite Lists"),
                      style: TextStyle(color: Colors.white, fontSize: 16),
                    ),
                  ),
                  IconButton(
                    icon: const Icon(
                      Icons.add_rounded,
                      color: Colors.cyanAccent,
                      size: 20,
                    ),
                    tooltip: AppMessages.text(context, "Create new list"),
                    onPressed: () async {
                      final name = await _showCreateListDialog();
                      if (name != null && name.isNotEmpty) {
                        await database.createFavoriteList(name);
                        lists = await database.getAllFavoriteLists();
                        setDialogState(() {});
                      }
                    },
                  ),
                ],
              ),
              content: SizedBox(
                width: 340,
                child: lists.isEmpty
                    ? Padding(
                        padding: EdgeInsets.symmetric(vertical: 24),
                        child: Center(
                          child: Text(
                            AppMessages.text(
                              context,
                              "No favorite lists yet.\nTap + to create one.",
                            ),
                            textAlign: TextAlign.center,
                            style: TextStyle(color: Colors.white38),
                          ),
                        ),
                      )
                    : ReorderableListView.builder(
                        shrinkWrap: true,
                        itemCount: lists.length,
                        onReorder: (oldIdx, newIdx) async {
                          if (newIdx > oldIdx) newIdx--;
                          final item = lists.removeAt(oldIdx);
                          lists.insert(newIdx, item);
                          setDialogState(() {});
                          // Persist new sort order
                          for (var i = 0; i < lists.length; i++) {
                            await (database.update(
                              database.favoriteLists,
                            )..where((t) => t.id.equals(lists[i].id))).write(
                              db.FavoriteListsCompanion(sortOrder: Value(i)),
                            );
                          }
                        },
                        itemBuilder: (ctx, index) {
                          final list = lists[index];
                          return ListTile(
                            key: ValueKey(list.id),
                            leading: const Icon(
                              Icons.drag_handle_rounded,
                              color: Colors.white38,
                              size: 18,
                            ),
                            title: Text(
                              '★ ${list.name}',
                              style: const TextStyle(
                                color: Colors.white70,
                                fontSize: 13,
                              ),
                            ),
                            trailing: Row(
                              mainAxisSize: MainAxisSize.min,
                              children: [
                                IconButton(
                                  icon: const Icon(
                                    Icons.edit_rounded,
                                    size: 16,
                                    color: Colors.white38,
                                  ),
                                  tooltip: AppMessages.text(context, "Rename"),
                                  onPressed: () async {
                                    final newName = await _showRenameDialog(
                                      list.name,
                                    );
                                    if (newName != null && newName.isNotEmpty) {
                                      await database.renameFavoriteList(
                                        list.id,
                                        newName,
                                      );
                                      lists = await database
                                          .getAllFavoriteLists();
                                      setDialogState(() {});
                                    }
                                  },
                                ),
                                IconButton(
                                  icon: const Icon(
                                    Icons.delete_outline_rounded,
                                    size: 16,
                                    color: Colors.redAccent,
                                  ),
                                  tooltip: AppMessages.text(context, "Delete"),
                                  onPressed: () async {
                                    final confirmed =
                                        await _showDeleteConfirmation(
                                          list.name,
                                        );
                                    if (confirmed == true) {
                                      await database.deleteFavoriteList(
                                        list.id,
                                      );
                                      lists = await database
                                          .getAllFavoriteLists();
                                      setDialogState(() {});
                                    }
                                  },
                                ),
                              ],
                            ),
                          );
                        },
                      ),
              ),
              actions: [
                TextButton(
                  onPressed: () => Navigator.pop(ctx),
                  child: Text(
                    AppMessages.text(context, "Done"),
                    style: TextStyle(color: Colors.cyanAccent),
                  ),
                ),
              ],
            );
          },
        );
      },
    );
    // Refresh lists after dialog closes
    final updated = await database.getAllFavoriteLists();
    final favIds = await database.getAllFavoritedChannelIds();
    if (mounted) {
      setState(() {
        _favoriteLists = updated;
        _favoritedChannelIds = favIds;
        _applyFilters();
      });
    }
  }

  Future<String?> _showRenameDialog(String currentName) async {
    final controller = TextEditingController(text: currentName);
    try {
      return await showDialog<String>(
        context: context,
        builder: (ctx) => AlertDialog(
          backgroundColor: BobTvPalette.raised,
          title: Text(
            AppMessages.text(context, "Rename List"),
            style: TextStyle(color: Colors.white),
          ),
          content: TextField(
            controller: controller,
            autofocus: true,
            style: const TextStyle(color: Colors.white),
            decoration: InputDecoration(
              filled: true,
              fillColor: Colors.white12,
              border: OutlineInputBorder(
                borderRadius: BorderRadius.circular(8),
                borderSide: BorderSide.none,
              ),
            ),
          ),
          actions: [
            TextButton(
              onPressed: () => Navigator.pop(ctx),
              child: Text(
                AppMessages.text(context, "Cancel"),
                style: TextStyle(color: Colors.white54),
              ),
            ),
            TextButton(
              onPressed: () => Navigator.pop(ctx, controller.text.trim()),
              child: Text(
                AppMessages.text(context, "Rename"),
                style: TextStyle(color: Colors.cyanAccent),
              ),
            ),
          ],
        ),
      );
    } finally {
      WidgetsBinding.instance.addPostFrameCallback((_) => controller.dispose());
    }
  }

  Future<bool?> _showDeleteConfirmation(String listName) {
    return showDialog<bool>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: BobTvPalette.raised,
        title: Text(
          AppMessages.text(context, "Delete List?"),
          style: TextStyle(color: Colors.white),
        ),
        content: Text(
          AppMessages.text(
            context,
            "Are you sure you want to delete \"{0}\"?\nChannels will not be deleted.",
            [listName],
          ),
          style: const TextStyle(color: Colors.white70),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx, false),
            child: Text(
              AppMessages.text(context, "Cancel"),
              style: TextStyle(color: Colors.white54),
            ),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, true),
            child: Text(
              AppMessages.text(context, "Delete"),
              style: TextStyle(color: Colors.redAccent),
            ),
          ),
        ],
      ),
    );
  }

  // ---------------------------------------------------------------------------
  // Inline guide view
  // ---------------------------------------------------------------------------

  static const _pixelsPerMinute = 3.0;

  Widget _buildGuideView() {
    if (_filteredChannels.isEmpty) {
      return Center(
        child: Text(
          AppMessages.text(context, "No channels match your filter"),
          style: TextStyle(color: Colors.white38),
        ),
      );
    }

    final database = ref.read(databaseProvider);
    final today = DateTime.now();
    final dayStart = DateTime.now().subtract(const Duration(hours: 3));
    final dayEnd = DateTime(
      today.year,
      today.month,
      today.day,
    ).add(const Duration(days: 1));

    final totalMinutes = dayEnd.difference(dayStart).inMinutes;
    final totalWidth = totalMinutes * _pixelsPerMinute;

    // Auto-scroll to "now" when guide view opens
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_guideScrollController.hasClients &&
          _guideScrollController.position.pixels == 0.0) {
        final now = DateTime.now();
        final nowMinFromStart = now.difference(dayStart).inMinutes;
        final target = (nowMinFromStart * _pixelsPerMinute - 100).clamp(
          0.0,
          _guideScrollController.position.maxScrollExtent,
        );
        _guideScrollController.jumpTo(target);
      }
    });

    final now = DateTime.now();
    final nowMinFromStart = now.difference(dayStart).inMinutes;
    final nowOffset = nowMinFromStart * _pixelsPerMinute;

    return Column(
      children: [
        // Time ruler row with "now" marker
        SizedBox(
          height: 28,
          child: Row(
            children: [
              const SizedBox(width: 200),
              Expanded(
                child: SingleChildScrollView(
                  controller: _guideScrollController,
                  scrollDirection: Axis.horizontal,
                  child: SizedBox(
                    width: totalWidth,
                    child: Stack(
                      children: [
                        // Hour labels
                        ...() {
                          final labels = <Widget>[];
                          var t = DateTime(
                            dayStart.year,
                            dayStart.month,
                            dayStart.day,
                            dayStart.hour,
                          );
                          if (t.isBefore(dayStart))
                            t = t.add(const Duration(hours: 1));
                          while (t.isBefore(dayEnd)) {
                            final offsetMin = t.difference(dayStart).inMinutes;
                            labels.add(
                              Positioned(
                                left: offsetMin * _pixelsPerMinute,
                                top: 0,
                                bottom: 0,
                                child: Padding(
                                  padding: const EdgeInsets.only(left: 4),
                                  child: Align(
                                    alignment: Alignment.centerLeft,
                                    child: Text(
                                      _formatTime(t),
                                      style: const TextStyle(
                                        fontSize: 10,
                                        color: Colors.white38,
                                      ),
                                    ),
                                  ),
                                ),
                              ),
                            );
                            t = t.add(const Duration(hours: 1));
                          }
                          return labels;
                        }(),
                        // "Now" marker with time label
                        Positioned(
                          left: nowOffset - 18,
                          top: 0,
                          bottom: 0,
                          child: SizedBox(
                            width: 36,
                            child: Center(
                              child: Text(
                                _formatTime(now),
                                style: const TextStyle(
                                  fontSize: 9,
                                  color: Colors.white,
                                  fontWeight: FontWeight.bold,
                                ),
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ],
          ),
        ),
        const Divider(height: 1, color: Colors.white12),
        // Channel rows — single ListView, each item has name + programmes
        Expanded(
          child: GestureDetector(
            onHorizontalDragUpdate: (details) {
              if (_guideScrollController.hasClients) {
                final newOffset =
                    (_guideScrollController.offset - details.delta.dx).clamp(
                      0.0,
                      _guideScrollController.position.maxScrollExtent,
                    );
                _guideScrollController.jumpTo(newOffset);
              }
              _resetGuideIdleTimer(dayStart);
            },
            onHorizontalDragEnd: (_) => _resetGuideIdleTimer(dayStart),
            child: ListenableBuilder(
              listenable: _guideScrollController,
              builder: (context, _) {
                final hOffset = _guideScrollController.hasClients
                    ? _guideScrollController.offset
                    : 0.0;
                return Stack(
                  children: [
                    ListView.builder(
                      controller: _guideVerticalController,
                      itemCount:
                          _filteredChannels.length + _guideFailoverGroupCount,
                      itemBuilder: (context, index) {
                        // Inject failover group rows at the top
                        if (index < _guideFailoverGroupCount) {
                          return _buildGuideFailoverGroupRow(
                            index,
                            database,
                            hOffset,
                            dayStart,
                            dayEnd,
                            totalMinutes: totalMinutes,
                            totalWidth: totalWidth,
                          );
                        }
                        index = index - _guideFailoverGroupCount;
                        final channel = _filteredChannels[index];
                        final isFav = _favoritedChannelIds.contains(channel.id);
                        final isSelected = index == _selectedIndex;
                        return Focus(
                          focusNode: index == 0 ? _firstChannelFocusNode : null,
                          autofocus: index == 0 && Platform.isAndroid,
                          onFocusChange: (hasFocus) {
                            if (hasFocus && Platform.isAndroid)
                              _selectChannel(index);
                          },
                          onKeyEvent: (node, event) {
                            final key = event.logicalKey;
                            final isCenterKey =
                                key == LogicalKeyboardKey.select ||
                                key == LogicalKeyboardKey.enter ||
                                key == LogicalKeyboardKey.gameButtonA;

                            // Long-press CENTER on TV remote → enter/toggle multi-select
                            if (Platform.isAndroid && isCenterKey) {
                              if (event is KeyDownEvent) {
                                _longPressChannelId = channel.id;
                                _longPressTimer?.cancel();
                                _longPressTimer = Timer(
                                  const Duration(milliseconds: 400),
                                  () {
                                    if (!mounted) return;
                                    setState(() {
                                      if (!_multiSelectMode) {
                                        _multiSelectMode = true;
                                        _multiSelectedChannelIds = {channel.id};
                                      } else {
                                        if (_multiSelectedChannelIds.contains(
                                          channel.id,
                                        )) {
                                          _multiSelectedChannelIds.remove(
                                            channel.id,
                                          );
                                        } else {
                                          _multiSelectedChannelIds.add(
                                            channel.id,
                                          );
                                        }
                                      }
                                    });
                                    _longPressChannelId = null;
                                  },
                                );
                                return KeyEventResult.handled;
                              }
                              if (event is KeyUpEvent) {
                                final wasLongPress =
                                    _longPressChannelId == null;
                                _longPressTimer?.cancel();
                                _longPressTimer = null;
                                _longPressChannelId = null;
                                if (wasLongPress) return KeyEventResult.handled;
                                if (_multiSelectMode) {
                                  setState(() {
                                    if (_multiSelectedChannelIds.contains(
                                      channel.id,
                                    )) {
                                      _multiSelectedChannelIds.remove(
                                        channel.id,
                                      );
                                    } else {
                                      _multiSelectedChannelIds.add(channel.id);
                                    }
                                  });
                                } else {
                                  _goFullscreen(channel);
                                }
                                return KeyEventResult.handled;
                              }
                              return KeyEventResult.handled;
                            }

                            if (event is! KeyDownEvent)
                              return KeyEventResult.ignored;
                            if (isCenterKey) {
                              if (_multiSelectMode) {
                                setState(() {
                                  if (_multiSelectedChannelIds.contains(
                                    channel.id,
                                  )) {
                                    _multiSelectedChannelIds.remove(channel.id);
                                  } else {
                                    _multiSelectedChannelIds.add(channel.id);
                                  }
                                });
                              } else {
                                _goFullscreen(channel);
                              }
                              return KeyEventResult.handled;
                            }
                            if (key == LogicalKeyboardKey.arrowLeft) {
                              _sidebarAllItemFocusNode.requestFocus();
                              return KeyEventResult.handled;
                            }
                            // BACK exits multi-select mode
                            if (_multiSelectMode &&
                                key == LogicalKeyboardKey.goBack) {
                              setState(() {
                                _multiSelectMode = false;
                                _multiSelectedChannelIds.clear();
                              });
                              return KeyEventResult.handled;
                            }
                            // MENU/contextMenu/F5 → toggle multi-select
                            if (key == LogicalKeyboardKey.contextMenu ||
                                key == LogicalKeyboardKey.f5) {
                              setState(() {
                                if (!_multiSelectMode) {
                                  _multiSelectMode = true;
                                  _multiSelectedChannelIds = {channel.id};
                                } else {
                                  if (_multiSelectedChannelIds.contains(
                                    channel.id,
                                  )) {
                                    _multiSelectedChannelIds.remove(channel.id);
                                  } else {
                                    _multiSelectedChannelIds.add(channel.id);
                                  }
                                }
                              });
                              return KeyEventResult.handled;
                            }
                            return KeyEventResult.ignored;
                          },
                          child: Builder(
                            builder: (context) {
                              final hasFocus = Focus.of(context).hasFocus;
                              return GestureDetector(
                                behavior: HitTestBehavior.opaque,
                                onTap: () {
                                  // Check modifier keys for multi-select
                                  final hwPressed = HardwareKeyboard
                                      .instance
                                      .logicalKeysPressed;
                                  // ignore: deprecated_member_use
                                  final rawPressed =
                                      RawKeyboard.instance.keysPressed;
                                  final shiftOrCmd =
                                      hwPressed.contains(
                                        LogicalKeyboardKey.shiftLeft,
                                      ) ||
                                      hwPressed.contains(
                                        LogicalKeyboardKey.shiftRight,
                                      ) ||
                                      hwPressed.contains(
                                        LogicalKeyboardKey.metaLeft,
                                      ) ||
                                      hwPressed.contains(
                                        LogicalKeyboardKey.metaRight,
                                      ) ||
                                      rawPressed.contains(
                                        LogicalKeyboardKey.shiftLeft,
                                      ) ||
                                      rawPressed.contains(
                                        LogicalKeyboardKey.shiftRight,
                                      ) ||
                                      rawPressed.contains(
                                        LogicalKeyboardKey.metaLeft,
                                      ) ||
                                      rawPressed.contains(
                                        LogicalKeyboardKey.metaRight,
                                      );
                                  try {
                                    File(
                                      '/tmp/click_debug.log',
                                    ).writeAsStringSync(
                                      '${DateTime.now()} GUIDE-TAP ch=${channel.name} shift=$shiftOrCmd multiMode=$_multiSelectMode hw=${hwPressed.map((k) => k.debugName).join(",")}\n',
                                      mode: FileMode.append,
                                    );
                                  } catch (_) {}
                                  if (shiftOrCmd) {
                                    setState(() {
                                      if (!_multiSelectMode) {
                                        _multiSelectMode = true;
                                        _multiSelectedChannelIds = {channel.id};
                                      } else {
                                        if (_multiSelectedChannelIds.contains(
                                          channel.id,
                                        )) {
                                          _multiSelectedChannelIds.remove(
                                            channel.id,
                                          );
                                        } else {
                                          _multiSelectedChannelIds.add(
                                            channel.id,
                                          );
                                        }
                                      }
                                    });
                                  } else if (_multiSelectMode) {
                                    setState(() {
                                      if (_multiSelectedChannelIds.contains(
                                        channel.id,
                                      )) {
                                        _multiSelectedChannelIds.remove(
                                          channel.id,
                                        );
                                      } else {
                                        _multiSelectedChannelIds.add(
                                          channel.id,
                                        );
                                      }
                                    });
                                  } else {
                                    _selectChannel(index);
                                  }
                                },
                                onSecondaryTapUp: (details) =>
                                    _showGuideChannelMenu(
                                      channel,
                                      details.globalPosition,
                                    ),
                                onLongPress: _multiSelectMode
                                    ? null
                                    : () {
                                        if (Platform.isAndroid) {
                                          setState(() {
                                            _multiSelectMode = true;
                                            _multiSelectedChannelIds = {
                                              channel.id,
                                            };
                                          });
                                        }
                                      },
                                child: Container(
                                  height: 48,
                                  decoration: BoxDecoration(
                                    color:
                                        (_multiSelectMode &&
                                            _multiSelectedChannelIds.contains(
                                              channel.id,
                                            ))
                                        ? BobTvPalette.action.withValues(
                                            alpha: 0.25,
                                          )
                                        : isSelected
                                        ? BobTvPalette.action.withValues(
                                            alpha: 0.25,
                                          )
                                        : hasFocus
                                        ? BobTvPalette.action.withValues(
                                            alpha: 0.15,
                                          )
                                        : Colors.transparent,
                                    border: Border(
                                      bottom: const BorderSide(
                                        color: Colors.white10,
                                        width: 0.5,
                                      ),
                                      left: isSelected
                                          ? const BorderSide(
                                              color: BobTvPalette.accent,
                                              width: 3,
                                            )
                                          : hasFocus
                                          ? const BorderSide(
                                              color: BobTvPalette.accent,
                                              width: 2,
                                            )
                                          : BorderSide.none,
                                    ),
                                  ),
                                  child: Row(
                                    children: [
                                      if (_multiSelectMode)
                                        Padding(
                                          padding: const EdgeInsets.only(
                                            left: 4,
                                            right: 4,
                                          ),
                                          child: Icon(
                                            _multiSelectedChannelIds.contains(
                                                  channel.id,
                                                )
                                                ? Icons.check_box
                                                : Icons.check_box_outline_blank,
                                            size: 18,
                                            color:
                                                _multiSelectedChannelIds
                                                    .contains(channel.id)
                                                ? BobTvPalette.accent
                                                : Colors.white38,
                                          ),
                                        ),
                                      // Fixed channel name
                                      Container(
                                        width: 200,
                                        decoration: const BoxDecoration(
                                          border: Border(
                                            right: BorderSide(
                                              color: Colors.white10,
                                              width: 0.5,
                                            ),
                                          ),
                                        ),
                                        padding: const EdgeInsets.symmetric(
                                          horizontal: 4,
                                        ),
                                        child: Row(
                                          children: [
                                            ClipRRect(
                                              borderRadius:
                                                  BorderRadius.circular(4),
                                              child:
                                                  channel.tvgLogo != null &&
                                                      channel
                                                          .tvgLogo!
                                                          .isNotEmpty
                                                  ? ServerImage.network(
                                                      channel.tvgLogo!,
                                                      width: 28,
                                                      height: 28,
                                                      fit: BoxFit.contain,
                                                      errorBuilder:
                                                          (
                                                            _,
                                                            __,
                                                            ___,
                                                          ) => Container(
                                                            width: 28,
                                                            height: 28,
                                                            color: BobTvPalette
                                                                .raised,
                                                            child: const Icon(
                                                              Icons.tv,
                                                              size: 14,
                                                              color: Colors
                                                                  .white24,
                                                            ),
                                                          ),
                                                    )
                                                  : Container(
                                                      width: 28,
                                                      height: 28,
                                                      color:
                                                          BobTvPalette.raised,
                                                      child: const Icon(
                                                        Icons.tv,
                                                        size: 14,
                                                        color: Colors.white24,
                                                      ),
                                                    ),
                                            ),
                                            const SizedBox(width: 4),
                                            Expanded(
                                              child: Column(
                                                mainAxisAlignment:
                                                    MainAxisAlignment.center,
                                                crossAxisAlignment:
                                                    CrossAxisAlignment.start,
                                                children: [
                                                  Text(
                                                    channel.name,
                                                    style: TextStyle(
                                                      fontSize: 11,
                                                      color: isSelected
                                                          ? Colors.white
                                                          : Colors.white70,
                                                      fontWeight: isSelected
                                                          ? FontWeight.bold
                                                          : FontWeight.normal,
                                                    ),
                                                    maxLines: 1,
                                                    overflow:
                                                        TextOverflow.ellipsis,
                                                  ),
                                                  Text(
                                                    [
                                                      _getProviderName(
                                                        channel.providerId,
                                                      ),
                                                      if (channel.groupTitle !=
                                                              null &&
                                                          channel
                                                              .groupTitle!
                                                              .isNotEmpty)
                                                        channel.groupTitle!,
                                                    ].join(' · '),
                                                    style: const TextStyle(
                                                      fontSize: 9,
                                                      color: Colors.white30,
                                                    ),
                                                    maxLines: 1,
                                                    overflow:
                                                        TextOverflow.ellipsis,
                                                  ),
                                                  if (isFav)
                                                    const Icon(
                                                      Icons.star_rounded,
                                                      color: Colors.amber,
                                                      size: 12,
                                                    ),
                                                ],
                                              ),
                                            ),
                                          ],
                                        ),
                                      ),
                                      // Programme blocks — clipped + translated
                                      Expanded(
                                        child: LayoutBuilder(
                                          builder: (context, constraints) {
                                            return ClipRect(
                                              child: OverflowBox(
                                                alignment: Alignment.centerLeft,
                                                maxWidth: totalWidth,
                                                child: Transform.translate(
                                                  offset: Offset(-hOffset, 0),
                                                  child:
                                                      _buildGuideRowProgrammes(
                                                        channel,
                                                        database,
                                                        dayStart,
                                                        dayEnd,
                                                        totalMinutes:
                                                            totalMinutes,
                                                        totalWidth: totalWidth,
                                                      ),
                                                ),
                                              ),
                                            );
                                          },
                                        ),
                                      ),
                                    ],
                                  ),
                                ),
                              );
                            }, // Builder builder
                          ), // Builder
                        ); // Focus
                      },
                    ),
                    // "Now" vertical line overlay
                    Positioned(
                      left: 200 + nowOffset - hOffset,
                      top: 0,
                      bottom: 0,
                      child: IgnorePointer(
                        child: Container(
                          width: 1.5,
                          color: Colors.white.withValues(alpha: 0.4),
                        ),
                      ),
                    ),
                  ],
                );
              },
            ),
          ),
        ),
      ],
    );
  }

  void _showGuideChannelMenu(db.Channel channel, Offset position) {
    final isFav = _favoritedChannelIds.contains(channel.id);
    final overlay = Overlay.of(context).context.findRenderObject() as RenderBox;
    showMenu<String>(
      context: context,
      position: RelativeRect.fromLTRB(
        position.dx,
        position.dy,
        overlay.size.width - position.dx,
        overlay.size.height - position.dy,
      ),
      items: [
        PopupMenuItem(
          value: 'play',
          child: Row(
            children: [
              const Icon(Icons.play_arrow, size: 18),
              const SizedBox(width: 8),
              Text(AppMessages.text(context, "Play")),
            ],
          ),
        ),
        PopupMenuItem(
          value: 'fullscreen',
          child: Row(
            children: [
              const Icon(Icons.fullscreen, size: 18),
              const SizedBox(width: 8),
              Text(AppMessages.text(context, "全屏")),
            ],
          ),
        ),
        const PopupMenuDivider(),
        PopupMenuItem(
          value: 'favorite',
          child: Row(
            children: [
              Icon(
                isFav ? Icons.star : Icons.star_border,
                size: 18,
                color: Colors.amber,
              ),
              const SizedBox(width: 8),
              Text(
                isFav
                    ? AppMessages.text(context, "取消收藏")
                    : AppMessages.text(context, "加入收藏"),
              ),
            ],
          ),
        ),
        PopupMenuItem(
          value: 'manage_favorites',
          child: Text(AppMessages.text(context, "管理收藏夹")),
        ),
        PopupMenuItem(
          value: 'epg_map',
          child: Row(
            children: [
              const Icon(Icons.link, size: 18),
              const SizedBox(width: 8),
              Text(AppMessages.text(context, "Map to EPG...")),
            ],
          ),
        ),
        PopupMenuItem(
          value: 'category',
          child: Row(
            children: [
              Icon(Icons.folder_open_rounded, size: 18),
              SizedBox(width: 8),
              Text(AppMessages.text(context, "变更分类")),
            ],
          ),
        ),
        const PopupMenuDivider(),
        PopupMenuItem(
          value: 'reminder',
          child: Row(
            children: [
              const Icon(Icons.alarm, size: 18),
              const SizedBox(width: 8),
              Text(AppMessages.text(context, "Set Reminder")),
            ],
          ),
        ),
        PopupMenuItem(
          value: 'record',
          child: Row(
            children: [
              const Icon(
                Icons.fiber_manual_record,
                size: 18,
                color: Colors.red,
              ),
              const SizedBox(width: 8),
              Text(AppMessages.text(context, "Record")),
            ],
          ),
        ),
        const PopupMenuDivider(),
        PopupMenuItem(
          value: 'rename',
          child: Row(
            children: [
              const Icon(Icons.edit, size: 18),
              const SizedBox(width: 8),
              Text(AppMessages.text(context, "Rename Channel")),
            ],
          ),
        ),
        PopupMenuItem(
          value: 'timeshift',
          child: Row(
            children: [
              const Icon(Icons.schedule, size: 18),
              const SizedBox(width: 8),
              Text(
                AppMessages.text(context, "Timeshift EPG{0}", [
                  _epgTimeshifts.containsKey(channel.id)
                      ? ' (${_epgTimeshifts[channel.id]! > 0 ? '+' : ''}${_epgTimeshifts[channel.id]!}h)'
                      : '',
                ]),
              ),
            ],
          ),
        ),
        PopupMenuItem(
          value: 'debug',
          child: Row(
            children: [
              const Icon(Icons.bug_report, size: 18),
              const SizedBox(width: 8),
              Text(AppMessages.text(context, "Debug Info")),
            ],
          ),
        ),
      ],
    ).then((value) {
      if (value == null || !mounted) return;
      switch (value) {
        case 'play':
          final idx = _filteredChannels.indexOf(channel);
          if (idx >= 0) _selectChannel(idx);
        case 'fullscreen':
          final idx = _filteredChannels.indexOf(channel);
          if (idx >= 0) {
            _selectChannel(idx);
            _goFullscreen(channel);
          }
        case 'favorite':
          unawaited(_handleRouteMenuFavorite(channel));
        case 'manage_favorites':
          unawaited(_showFavoriteListSheet(channel));
        case 'epg_map':
          _showInlineEpgMapping(channel);
        case 'category':
          unawaited(_changeChannelCategory(channel));
        case 'reminder':
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: Text(AppMessages.text(context, "Reminders coming soon")),
            ),
          );
        case 'record':
          ScaffoldMessenger.of(context).showSnackBar(
            SnackBar(
              content: Text(AppMessages.text(context, "Recording coming soon")),
            ),
          );
        case 'rename':
          _renameChannel(channel);
        case 'timeshift':
          _showTimeshiftDialog(channel);
        case 'debug':
          final ps = ref.read(playerServiceProvider);
          ChannelDebugDialog.show(
            context,
            channel,
            ps,
            mappedEpgId: _getEpgId(channel),
            originalName: channel.tvgName ?? channel.name,
            currentProviderName: ref
                .read(streamAlternativesProvider)
                .providerName(channel.providerId),
            alternatives: _getFailoverAlts(channel),
          );
      }
    });
  }

  Widget _buildGuideRowProgrammes(
    db.Channel channel,
    db.AppDatabase database,
    DateTime dayStart,
    DateTime dayEnd, {
    required int totalMinutes,
    required double totalWidth,
  }) {
    final epgId = _getEpgId(channel);
    if (epgId == null) {
      return Center(
        child: Text(
          AppMessages.text(context, "No EPG"),
          style: TextStyle(fontSize: 10, color: Colors.white24),
        ),
      );
    }

    final shiftHours = _epgTimeshifts[channel.id] ?? 0;
    final fetchShift = Duration(hours: shiftHours);

    return FutureBuilder<List<db.EpgProgramme>>(
      future: database.getProgrammes(
        epgChannelId: epgId,
        start: dayStart.subtract(fetchShift),
        end: dayEnd.subtract(fetchShift),
      ),
      builder: (context, snapshot) {
        if (!snapshot.hasData || snapshot.data!.isEmpty) {
          return Center(
            child: Text(
              AppMessages.text(context, "No EPG data"),
              style: TextStyle(fontSize: 10, color: Colors.white24),
            ),
          );
        }

        final programmes = snapshot.data!;
        final now = DateTime.now();
        final shift = Duration(hours: _epgTimeshifts[channel.id] ?? 0);

        return SizedBox(
          width: totalWidth,
          child: Stack(
            children: programmes.map((prog) {
              final shiftedStart = prog.start.add(shift);
              final shiftedStop = prog.stop.add(shift);
              final startMin = shiftedStart
                  .difference(dayStart)
                  .inMinutes
                  .clamp(0, totalMinutes);
              final endMin = shiftedStop
                  .difference(dayStart)
                  .inMinutes
                  .clamp(0, totalMinutes);
              final durationMin = (endMin - startMin).clamp(1, totalMinutes);
              final left = startMin * _pixelsPerMinute;
              final width = durationMin * _pixelsPerMinute;
              final isCurrent =
                  now.isAfter(shiftedStart) && now.isBefore(shiftedStop);

              // For the current programme, clamp text so it stays visible
              // when the cell starts before the visible scroll area
              double textPadLeft = 4.0;
              if (isCurrent && _guideScrollController.hasClients) {
                final scrollOffset = _guideScrollController.position.pixels;
                if (left < scrollOffset && left + width > scrollOffset) {
                  textPadLeft = (scrollOffset - left) + 4.0;
                  // Don't push text past 60% of cell width
                  textPadLeft = textPadLeft.clamp(4.0, width * 0.6);
                }
              }

              return Positioned(
                left: left,
                width: width,
                top: 2,
                bottom: 2,
                child: Container(
                  margin: const EdgeInsets.symmetric(horizontal: 0.5),
                  padding: EdgeInsets.only(
                    left: textPadLeft,
                    right: 4,
                    top: 2,
                    bottom: 2,
                  ),
                  decoration: BoxDecoration(
                    color: isCurrent
                        ? BobTvPalette.action.withValues(alpha: 0.3)
                        : BobTvPalette.raised,
                    borderRadius: BorderRadius.circular(3),
                    border: isCurrent
                        ? Border.all(color: BobTvPalette.accent, width: 1)
                        : null,
                  ),
                  child: Text(
                    prog.title,
                    style: TextStyle(
                      fontSize: 10,
                      color: isCurrent ? Colors.white : Colors.white54,
                    ),
                    maxLines: 2,
                    overflow: TextOverflow.ellipsis,
                  ),
                ),
              );
            }).toList(),
          ),
        );
      },
    );
  }

  void _renameFavoriteList(db.FavoriteList list) async {
    final controller = TextEditingController(text: list.name);
    final newName = await showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: BobTvPalette.panel,
        title: Text(
          AppMessages.text(context, "Rename List"),
          style: TextStyle(color: Colors.white),
        ),
        content: SizedBox(
          width: 300,
          child: TextFormField(
            controller: controller,
            autofocus: true,
            style: const TextStyle(color: Colors.white),
            decoration: InputDecoration(
              hintText: AppMessages.text(context, "List name"),
              hintStyle: TextStyle(color: Colors.white38),
            ),
            onFieldSubmitted: (v) => Navigator.pop(ctx, v.trim()),
          ),
        ),
        actions: [
          TextButton(
            onPressed: () => Navigator.pop(ctx),
            child: Text(AppMessages.text(context, "Cancel")),
          ),
          TextButton(
            onPressed: () => Navigator.pop(ctx, controller.text.trim()),
            child: Text(AppMessages.text(context, "Rename")),
          ),
        ],
      ),
    );
    WidgetsBinding.instance.addPostFrameCallback((_) => controller.dispose());
    if (newName != null && newName.isNotEmpty && newName != list.name) {
      if (!mounted) return;
      final database = ref.read(databaseProvider);
      await database.renameFavoriteList(list.id, newName);
      if (!mounted) return;
      _loadChannels();
    }
  }
}

/// Helper for inline EPG mapping dialog.
class _EpgCandidate {
  final String channelId;
  final String displayName;
  final String sourceId;
  final String sourceName;
  const _EpgCandidate(
    this.channelId,
    this.displayName,
    this.sourceId,
    this.sourceName,
  );
}

/// Reads mpv properties to show resolution, aspect ratio, and audio channel badges.
class _StreamInfoBadges extends StreamInfoBadges {
  const _StreamInfoBadges({required super.playerService});
}
