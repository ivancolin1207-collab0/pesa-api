// lib/services/config_service.dart
// Gestiona la configuracion persistente de la app (URL del servidor, timeout, etc.)
import 'package:flutter/foundation.dart';
import 'package:flutter_secure_storage/flutter_secure_storage.dart';
import 'package:shared_preferences/shared_preferences.dart';

class ConfigService {
  static final ConfigService instance = ConfigService._();
  ConfigService._();

  static const _storage = FlutterSecureStorage(
    aOptions: AndroidOptions(encryptedSharedPreferences: true),
  );
  static const _legacyStorage = FlutterSecureStorage();
  static const _kServerUrl   = 'server_url';
  static const _kConnTimeout = 'conn_timeout_sec';
  static const _kSyncTimeout = 'sync_timeout_sec';

  static const defaultServerUrl   = 'https://pesa-api-za9i.onrender.com';
  static const defaultConnTimeout = 90;   // Render: toleramos hasta 90s de cold-start
  static const defaultSyncTimeout = 120;

  /// Normaliza y protege contra URLs vacías o localhost/loopback accidentales en producción.
  static String sanitizeServerUrl(String? raw) {
    final clean = (raw ?? '').trim().replaceAll(RegExp(r'/+$'), '');
    if (clean.isEmpty) return defaultServerUrl;
    final uri = Uri.tryParse(clean);
    if (uri == null || !(uri.scheme == 'http' || uri.scheme == 'https') || uri.host.isEmpty) {
      return defaultServerUrl;
    }
    final h = uri.host.toLowerCase();
    if (h == '127.0.0.1' || h == 'localhost' || h == '0.0.0.0' || h == '10.0.2.2' || h == '::1') {
      return defaultServerUrl;
    }
    return clean;
  }

  Future<String?> _readSafe(String key) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      final pVal = prefs.getString(key);
      if (pVal != null && pVal.trim().isNotEmpty) return pVal.trim();
    } catch (_) {}
    for (final st in const [_storage, _legacyStorage]) {
      try {
        final sVal = await st.read(key: key);
        if (sVal != null && sVal.trim().isNotEmpty) return sVal.trim();
      } catch (e) {
        debugPrint('[ConfigService] SecureStorage read($key) error: $e');
      }
    }
    return null;
  }

  Future<void> _writeSafe(String key, String value) async {
    try {
      final prefs = await SharedPreferences.getInstance();
      await prefs.setString(key, value);
    } catch (_) {}
    try {
      await _storage.write(key: key, value: value);
    } catch (e) {
      debugPrint('[ConfigService] SecureStorage write($key) error: $e');
    }
  }

  Future<String> getServerUrl() async {
    final saved = await _readSafe(_kServerUrl);
    final sanitized = sanitizeServerUrl(saved);
    if (saved == null || saved.isEmpty || sanitized != saved) {
      await _writeSafe(_kServerUrl, sanitized);
    }
    return sanitized;
  }

  Future<int> getConnTimeout() async {
    final s = await _readSafe(_kConnTimeout);
    return int.tryParse(s ?? '') ?? defaultConnTimeout;
  }

  Future<int> getSyncTimeout() async {
    final s = await _readSafe(_kSyncTimeout);
    return int.tryParse(s ?? '') ?? defaultSyncTimeout;
  }

  Future<void> setServerUrl(String url) async {
    final clean = sanitizeServerUrl(url);
    await _writeSafe(_kServerUrl, clean);
  }

  Future<void> setConnTimeout(int seconds) async =>
      _writeSafe(_kConnTimeout, seconds.toString());

  Future<void> setSyncTimeout(int seconds) async =>
      _writeSafe(_kSyncTimeout, seconds.toString());

  Future<void> resetToDefaults() async {
    await _writeSafe(_kServerUrl, defaultServerUrl);
    await _writeSafe(_kConnTimeout, defaultConnTimeout.toString());
    await _writeSafe(_kSyncTimeout, defaultSyncTimeout.toString());
  }
}
