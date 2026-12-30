// ============================================================================
// チャスキ (Chaski) v10.0 — 改革A+B+C全部入り (永続FIFOパイプ・仮名直結・実カーソル・INPUTMODE_CONVERSION・ToUnicodeEx非破壊・VK_PACKET) TSF DLL
//
// v7.5 の新機能 (v7.4 の ITfTextEditSink / 安全確定 / Per-Monitor DPI を完全継承):
//  1. 非同期ライブ変換・Zenzai 補正更新タイマー (LiveTimer):
//     - 同期 sleep 待ちゼロ。pending_cb_ms 後に {"op":"poll_live","gen":N} を非同期実行。
//     - 次のキー入力やクリックが来たら即 KillTimer でキャンセルし打鍵が一切詰まらない。
//  2. 選択文字列の再変換 (選択中変換キー + ITfFunctionProvider / ITfFnReconversion):
//     - 確定済み文字列を選択して変換キーを押す（または右クリック再変換）だけで読み逆引き→再変換。
//  3. 単独 Delete / Home / End キー対応（未確定内の標準編集を網羅）。
//  4. 候補ウィンドウの右クリックメニュー（「先頭に固定」「固定を解除」「履歴から削除」）。
//  5. 候補注釈 (cand_descs: [環境依存]・固定・計算等) の控えめ右側表示。
//  6. 未確定の読みルビ (RubyOverlay: トレイの show_live_ruby で ON/OFF 切替可能)。
// ============================================================================
#define UNICODE
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#define NOMINMAX

#include <windows.h>
#include <olectl.h>
#include <msctf.h>
#include <textstor.h>
#include <initguid.h>   // この翻訳単位で TSATTRID_* の GUID を定義する
#include <tsattrs.h>   // 診断: TSATTRID_Font_SizePts
#include <inputscope.h>
#include <ctffunc.h>
#include <d2d1.h>
#include <dwrite.h>
#ifndef TF_LBI_STYLE_SHOWNINTRAY
#define TF_LBI_STYLE_SHOWNINTRAY 0x00002000
#endif
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>
#include <algorithm>
#include <string>
#include <atomic>
#include <thread>
#include <memory>
#include <vector>

#pragma comment(lib, "user32.lib")
#pragma comment(lib, "gdi32.lib")
#pragma comment(lib, "advapi32.lib")
#pragma comment(lib, "ole32.lib")
#pragma comment(lib, "oleaut32.lib")
#pragma comment(lib, "uuid.lib")
#pragma comment(lib, "d2d1.lib")
#pragma comment(lib, "dwrite.lib")

// ============================================================================
// 1. 独立 GUID 定義 (チャスキ v7 系統)
// ============================================================================
static const GUID CLSID_ChaskiV7TextService =
{ 0x9a7c5e14, 0x7b22, 0x4d81, { 0x9e, 0x4a, 0x2f, 0x8c, 0x10, 0x7b, 0x3e, 0x70 } };

static const GUID GUID_ChaskiV7Profile =
{ 0x9a7c5e14, 0x7b22, 0x4d81, { 0x9e, 0x4a, 0x2f, 0x8c, 0x10, 0x7b, 0x3e, 0x71 } };

static const GUID GUID_ChaskiV7AttrKochaku =
{ 0x9a7c5e14, 0x7b22, 0x4d81, { 0x9e, 0x4a, 0x2f, 0x8c, 0x10, 0x7b, 0x3e, 0x72 } };

static const GUID GUID_ChaskiV7AttrKassei =
{ 0x9a7c5e14, 0x7b22, 0x4d81, { 0x9e, 0x4a, 0x2f, 0x8c, 0x10, 0x7b, 0x3e, 0x73 } };

static const GUID GUID_ChaskiV7AttrFocus =
{ 0x9a7c5e14, 0x7b22, 0x4d81, { 0x9e, 0x4a, 0x2f, 0x8c, 0x10, 0x7b, 0x3e, 0x74 } };

static const GUID GUID_ChaskiV7AttrRoma =
{ 0x9a7c5e14, 0x7b22, 0x4d81, { 0x9e, 0x4a, 0x2f, 0x8c, 0x10, 0x7b, 0x3e, 0x75 } };

static const GUID GUID_LBI_INPUTMODE_CHASKI =
{ 0xb5a73cd1, 0x8355, 0x426b, { 0xa1, 0x61, 0x25, 0x98, 0x08, 0xf2, 0x6b, 0x14 } };

static const GUID GUID_CHASKI_IMMERSIVE =
{ 0x34745c63, 0xb2f0, 0x4784, { 0x8b, 0x67, 0x5e, 0x12, 0xc8, 0x70, 0x1a, 0x31 } };

static const GUID GUID_CHASKI_SYSTRAY =
{ 0x13a016df, 0x560b, 0x46cd, { 0x94, 0x7a, 0x4c, 0x3a, 0xf1, 0xe0, 0xe3, 0x5d } };

static const wchar_t* CHASKI_DISPLAY_NAME = L"はゆま";   // 正式名称（2026-11-30 旦那様の決定。旧仮称: チャスキ。駅馬＝古代の公用の馬）
static const wchar_t* CHASKI_PIPE_NAME    = L"\\\\.\\pipe\\chaski_v10";

static HINSTANCE g_hInst = nullptr;
static LONG g_dllRefCount = 0;

static void DllAddRef() { InterlockedIncrement(&g_dllRefCount); }
static void DllRelease() { InterlockedDecrement(&g_dllRefCount); }

struct SelfEditGuard {
    int& depth;
    explicit SelfEditGuard(int& d) : depth(d) { ++depth; }
    ~SelfEditGuard() { if (depth > 0) --depth; }
};

// ============================================================================
// 2. UTF-8 / UTF-16 / 軽量 JSON ユーティリティ
// ============================================================================
static std::string WideToUtf8(const std::wstring& ws) {
    if (ws.empty()) return {};
    int len = WideCharToMultiByte(CP_UTF8, 0, ws.data(), (int)ws.size(), nullptr, 0, nullptr, nullptr);
    if (len <= 0) return {};
    std::string out(len, '\0');
    WideCharToMultiByte(CP_UTF8, 0, ws.data(), (int)ws.size(), &out[0], len, nullptr, nullptr);
    return out;
}

static std::wstring Utf8ToWide(const std::string& s) {
    if (s.empty()) return {};
    int len = MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), nullptr, 0);
    if (len <= 0) return {};
    std::wstring out(len, L'\0');
    MultiByteToWideChar(CP_UTF8, 0, s.data(), (int)s.size(), &out[0], len);
    return out;
}

static std::string JsonEscape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '\"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", (unsigned int)c);
                    out += buf;
                } else {
                    out.push_back((char)c);
                }
        }
    }
    return out;
}

static int HexVal(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static bool ParseJsonStringAt(const std::string& j, size_t& pos, std::string& out) {
    if (pos >= j.size() || j[pos] != '\"') return false;
    ++pos;
    out.clear();
    while (pos < j.size()) {
        char c = j[pos++];
        if (c == '\"') return true;
        if (c == '\\' && pos < j.size()) {
            char e = j[pos++];
            switch (e) {
                case '\"': out.push_back('\"'); break;
                case '\\': out.push_back('\\'); break;
                case '/':  out.push_back('/'); break;
                case 'b':  out.push_back('\b'); break;
                case 'f':  out.push_back('\f'); break;
                case 'n':  out.push_back('\n'); break;
                case 'r':  out.push_back('\r'); break;
                case 't':  out.push_back('\t'); break;
                case 'u':
                    if (pos + 4 <= j.size()) {
                        int h0 = HexVal(j[pos]), h1 = HexVal(j[pos+1]), h2 = HexVal(j[pos+2]), h3 = HexVal(j[pos+3]);
                        if (h0 >= 0 && h1 >= 0 && h2 >= 0 && h3 >= 0) {
                            unsigned int cp = (h0 << 12) | (h1 << 8) | (h2 << 4) | h3;
                            pos += 4;
                            if (cp >= 0xD800 && cp <= 0xDBFF && pos + 6 <= j.size() && j[pos] == '\\' && j[pos+1] == 'u') {
                                int l0 = HexVal(j[pos+2]), l1 = HexVal(j[pos+3]), l2 = HexVal(j[pos+4]), l3 = HexVal(j[pos+5]);
                                if (l0 >= 0 && l1 >= 0 && l2 >= 0 && l3 >= 0) {
                                    unsigned int lo = (l0 << 12) | (l1 << 8) | (l2 << 4) | l3;
                                    if (lo >= 0xDC00 && lo <= 0xDFFF) {
                                        cp = 0x10000 + (((cp - 0xD800) << 10) | (lo - 0xDC00));
                                        pos += 6;
                                    }
                                }
                            }
                            if (cp < 0x80) {
                                out.push_back((char)cp);
                            } else if (cp < 0x800) {
                                out.push_back((char)(0xC0 | (cp >> 6)));
                                out.push_back((char)(0x80 | (cp & 0x3F)));
                            } else if (cp < 0x10000) {
                                out.push_back((char)(0xE0 | (cp >> 12)));
                                out.push_back((char)(0x80 | ((cp >> 6) & 0x3F)));
                                out.push_back((char)(0x80 | (cp & 0x3F)));
                            } else {
                                out.push_back((char)(0xF0 | (cp >> 18)));
                                out.push_back((char)(0x80 | ((cp >> 12) & 0x3F)));
                                out.push_back((char)(0x80 | ((cp >> 6) & 0x3F)));
                                out.push_back((char)(0x80 | (cp & 0x3F)));
                            }
                        }
                    }
                    break;
                default: out.push_back(e); break;
            }
        } else {
            out.push_back(c);
        }
    }
    return false;
}

static size_t FindJsonKeyVal(const std::string& j, const char* key) {
    std::string pat = std::string("\"") + key + "\"";
    size_t pos = 0;
    while (true) {
        size_t f = j.find(pat, pos);
        if (f == std::string::npos) return std::string::npos;
        size_t p = f + pat.size();
        while (p < j.size() && (j[p] == ' ' || j[p] == '\t' || j[p] == '\r' || j[p] == '\n')) ++p;
        if (p < j.size() && j[p] == ':') {
            ++p;
            while (p < j.size() && (j[p] == ' ' || j[p] == '\t' || j[p] == '\r' || j[p] == '\n')) ++p;
            return p;
        }
        pos = f + 1;
    }
}

static std::string JsonGetStr(const std::string& j, const char* key, const std::string& defVal = "") {
    size_t p = FindJsonKeyVal(j, key);
    if (p == std::string::npos) return defVal;
    std::string s;
    if (ParseJsonStringAt(j, p, s)) return s;
    return defVal;
}

static bool JsonGetBool(const std::string& j, const char* key, bool defVal = false) {
    size_t p = FindJsonKeyVal(j, key);
    if (p == std::string::npos) return defVal;
    if (j.compare(p, 4, "true") == 0) return true;
    if (j.compare(p, 5, "false") == 0) return false;
    return defVal;
}

static int JsonGetInt(const std::string& j, const char* key, int defVal = 0) {
    size_t p = FindJsonKeyVal(j, key);
    if (p == std::string::npos) return defVal;
    char* endp = nullptr;
    long v = std::strtol(j.c_str() + p, &endp, 10);
    return (endp != j.c_str() + p) ? (int)v : defVal;
}

static float JsonGetFloat(const std::string& j, const char* key, float defVal = 0.0f) {
    size_t p = FindJsonKeyVal(j, key);
    if (p == std::string::npos) return defVal;
    char* endp = nullptr;
    float v = std::strtof(j.c_str() + p, &endp);
    return (endp != j.c_str() + p) ? v : defVal;
}

static std::vector<std::wstring> JsonGetWStrArray(const std::string& j, const char* key) {
    std::vector<std::wstring> res;
    size_t p = FindJsonKeyVal(j, key);
    if (p == std::string::npos || p >= j.size() || j[p] != '[') return res;
    ++p;
    while (p < j.size()) {
        while (p < j.size() && (j[p] == ' ' || j[p] == '\t' || j[p] == '\r' || j[p] == '\n' || j[p] == ',')) ++p;
        if (p >= j.size() || j[p] == ']') break;
        if (j[p] == '\"') {
            std::string s;
            if (ParseJsonStringAt(j, p, s)) res.push_back(Utf8ToWide(s));
        } else {
            break;
        }
    }
    return res;
}

// ============================================================================
// 3. chaski_style.json ホットリロード設定 (show_live_ruby 対応)
// ============================================================================
static D2D1_COLOR_F ParseHexColor(const std::string& hex, int alpha255) {
    unsigned int r = 0x33, g = 0x33, b = 0x33;
    if (!hex.empty()) {
        const char* p = (hex[0] == '#') ? hex.c_str() + 1 : hex.c_str();
        if (std::strlen(p) >= 6) {
            unsigned int v = (unsigned int)std::strtoul(p, nullptr, 16);
            r = (v >> 16) & 0xFF;
            g = (v >> 8) & 0xFF;
            b = v & 0xFF;
        }
    }
    float a = std::max(0.0f, std::min(1.0f, alpha255 / 255.0f));
    return D2D1::ColorF(r / 255.0f, g / 255.0f, b / 255.0f, a);
}

struct ChaskiStyle {
    std::wstring ghostFont      = L"M PLUS Rounded 1c";
    std::wstring ghostFallback  = L"M PLUS 1";
    int          ghostWeight    = 300;
    float        ghostSizePt    = 11.5f;
    D2D1_COLOR_F ghostColor     = D2D1::ColorF(0.42f, 0.40f, 0.38f, 0.90f);
    D2D1_COLOR_F dividerColor   = D2D1::ColorF(0.54f, 0.52f, 0.48f, 0.57f);

    std::wstring candFont       = L"M PLUS Rounded 1c";
    std::wstring candFallback   = L"M PLUS 1";
    int          candWeight     = 400;
    float        candSizePt     = 10.8f;
    D2D1_COLOR_F candTextColor  = D2D1::ColorF(0.15f, 0.14f, 0.13f, 1.0f);
    D2D1_COLOR_F candSelText    = D2D1::ColorF(0.06f, 0.055f, 0.05f, 1.0f);
    D2D1_COLOR_F candNumColor   = D2D1::ColorF(0.56f, 0.54f, 0.50f, 1.0f);
    D2D1_COLOR_F candBgColor    = D2D1::ColorF(0.99f, 0.984f, 0.98f, 0.96f);
    D2D1_COLOR_F candSelBg      = D2D1::ColorF(0.886f, 0.867f, 0.827f, 0.99f);
    D2D1_COLOR_F candBorder     = D2D1::ColorF(0.24f, 0.22f, 0.20f, 0.17f);
    D2D1_COLOR_F candAccent     = D2D1::ColorF(0.17f, 0.15f, 0.14f, 0.97f);
    int          candRowPadY    = 5;
    int          candPadX       = 12;
    float        candCornerRad  = 4.0f;
    bool         showLiveRuby   = false;
    bool         zenkakuSpaceJa = true;   // R-94: IME オンの空白は全角（未確定が空でも脳へ送る）
    bool         candAutoTheme  = true;   // v11: 背景の明暗を見て、候補の色を、読みやすい色に自動で替える
    bool         meterEnabled   = true;   // R-120: 候補が複数ページのとき、窓の上端に、ページの棒を出す
    int          meterW         = 4;      // 棒の幅（96dpi のピクセル。拡大後に一度だけ整数に丸める）
    int          meterH         = 8;      // 棒の高さ
    int          meterGap       = 3;      // 棒の間
    float        meterRatio     = 1.5f;   // 下端の半楕円の、縦の半径÷横の半径
    D2D1_COLOR_F noteFace = D2D1::ColorF(0xF4 / 255.0f, 0xED / 255.0f, 0xCB / 255.0f, 1.0f);   // R-169: 付箋の色（kageji_note_color）
    D2D1_COLOR_F noteFlap = D2D1::ColorF(0xE4 / 255.0f, 0xDB / 255.0f, 0xB0 / 255.0f, 1.0f);   // 捲れの裏（kageji_note_fold）
    int          ghostDescentPct = 20;   // R-170: 本文の字の底（ベースライン）を、キャレット矩形の下端から、高さのこのパーセント上に置く（-1で従来の中央ぞろえ）
    float        noteFoldSize = 6.0f;   // 捲れの大きさ（px、kageji_note_fold_size。0で捲れなし）
    D2D1_COLOR_F noteText = D2D1::ColorF(0x3D / 255.0f, 0x38 / 255.0f, 0x2B / 255.0f, 0.42f);  // 札の上の影字（kageji_note_text）
    int          ghostPlate     = 2;   // R-169: 影字の下の背景色の板（kageji_plate）。0=off／1=auto（右に文字があるときだけ）／2=always（常板）
    bool         ghostAutoTheme = true;   // v11: 背景の明暗を見て、影字の色（本文と同じ字の透過）を、自動で決める。候補窓の自動（cand_auto_theme）とは、別

    FILETIME     lastWrite      = { 0, 0 };
    ULONGLONG    lastCheckTick  = 0;

    static std::wstring GetStylePath() {
        wchar_t mod[MAX_PATH] = {};
        if (!GetModuleFileNameW(g_hInst, mod, MAX_PATH)) return {};
        std::wstring p(mod);
        size_t slash = p.find_last_of(L"\\/");
        if (slash != std::wstring::npos) p.resize(slash + 1);
        return p + L"chaski_style.json";
    }

    bool ReloadIfChanged() {
        ULONGLONG now = GetTickCount64();
        if (lastCheckTick != 0 && (now - lastCheckTick) < 450) return false;
        lastCheckTick = now;

        std::wstring path = GetStylePath();
        if (path.empty()) return false;
        WIN32_FILE_ATTRIBUTE_DATA fad = {};
        if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &fad)) return false;
        if (fad.ftLastWriteTime.dwLowDateTime == lastWrite.dwLowDateTime &&
            fad.ftLastWriteTime.dwHighDateTime == lastWrite.dwHighDateTime) {
            return false;
        }
        lastWrite = fad.ftLastWriteTime;

        HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                               nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (h == INVALID_HANDLE_VALUE) return false;
        DWORD sz = GetFileSize(h, nullptr);
        std::string buf;
        if (sz > 0 && sz < 131072) {
            buf.resize(sz);
            DWORD nr = 0;
            ReadFile(h, &buf[0], sz, &nr, nullptr);
            buf.resize(nr);
        }
        CloseHandle(h);
        if (buf.empty()) return false;

        ghostFont     = Utf8ToWide(JsonGetStr(buf, "ghost_font", "M PLUS Rounded 1c"));
        ghostFallback = Utf8ToWide(JsonGetStr(buf, "ghost_fallback", "M PLUS 1"));
        ghostWeight   = JsonGetInt(buf, "ghost_weight", 300);
        ghostSizePt   = JsonGetFloat(buf, "ghost_size_pt", 11.5f);
        ghostColor    = ParseHexColor(JsonGetStr(buf, "ghost_color", "#6B6760"), JsonGetInt(buf, "ghost_alpha", 230));
        dividerColor  = ParseHexColor(JsonGetStr(buf, "ghost_divider_color", "#8A847A"), JsonGetInt(buf, "ghost_divider_alpha", 145));

        candFont      = Utf8ToWide(JsonGetStr(buf, "cand_font", "M PLUS Rounded 1c"));
        candFallback  = Utf8ToWide(JsonGetStr(buf, "cand_fallback", "M PLUS 1"));
        candWeight    = JsonGetInt(buf, "cand_weight", 400);
        candSizePt    = JsonGetFloat(buf, "cand_size_pt", 10.8f);
        candTextColor = ParseHexColor(JsonGetStr(buf, "cand_text_color", "#262421"), 255);
        candSelText   = ParseHexColor(JsonGetStr(buf, "cand_sel_text_color", "#0F0E0C"), 255);
        candNumColor  = ParseHexColor(JsonGetStr(buf, "cand_num_color", "#8E8980"), 255);
        candBgColor   = ParseHexColor(JsonGetStr(buf, "cand_bg_color", "#FCFBFA"), JsonGetInt(buf, "cand_bg_alpha", 245));
        candSelBg     = ParseHexColor(JsonGetStr(buf, "cand_sel_bg_color", "#E2DDD3"), JsonGetInt(buf, "cand_sel_bg_alpha", 252));
        candBorder    = ParseHexColor(JsonGetStr(buf, "cand_border_color", "#3C3832"), JsonGetInt(buf, "cand_border_alpha", 42));
        candAccent    = ParseHexColor(JsonGetStr(buf, "cand_accent_color", "#2B2723"), JsonGetInt(buf, "cand_accent_alpha", 248));
        candRowPadY   = JsonGetInt(buf, "cand_row_pad_y", 5);
        candPadX      = JsonGetInt(buf, "cand_pad_x", 12);
        candCornerRad = JsonGetFloat(buf, "cand_corner_radius", 4.0f);
        showLiveRuby  = JsonGetBool(buf, "show_live_ruby", false);
        zenkakuSpaceJa = JsonGetBool(buf, "zenkaku_space_ja", true);
        candAutoTheme = JsonGetBool(buf, "cand_auto_theme", true);
        ghostAutoTheme = JsonGetBool(buf, "ghost_auto_theme", true);
        noteFace = ParseHexColor(JsonGetStr(buf, "kageji_note_color", "#F4EDCB"), 255);
        noteFlap = ParseHexColor(JsonGetStr(buf, "kageji_note_fold", "#E4DBB0"), 255);
        noteFoldSize = (float)JsonGetInt(buf, "kageji_note_fold_size", 6);
        ghostDescentPct = JsonGetInt(buf, "ghost_descent_pct", 20);
        noteText = ParseHexColor(JsonGetStr(buf, "kageji_note_text", "#3D382B"), JsonGetInt(buf, "kageji_note_text_alpha", 107));
        { std::string pm = JsonGetStr(buf, "kageji_plate", "always"); ghostPlate = (pm == "off" || pm == "false") ? 0 : (pm == "auto" ? 1 : 2); }
        meterEnabled   = JsonGetBool(buf, "meter_enabled", true);
        meterW         = std::max(1, std::min(32, JsonGetInt(buf, "meter_bar_w", 4)));
        meterH         = std::max(2, std::min(32, JsonGetInt(buf, "meter_bar_h", 8)));
        meterGap       = std::max(1, std::min(32, JsonGetInt(buf, "meter_gap", 3)));
        meterRatio     = std::max(1.0f, std::min(2.0f, JsonGetFloat(buf, "meter_tip_ratio", 1.5f)));
        return true;
    }
};

// ============================================================================
// 3b. chaski_keymap.json ホットリロード設定 (ビルドなしで巡改・素戻し・モード切替キーを変更)
// ============================================================================
struct ChaskiKeymap {
    UINT rawRevertVk              = VK_F5;

    FILETIME  lastWrite     = { 0, 0 };
    ULONGLONG lastCheckTick = 0;

    static std::wstring GetKeymapPath() {
        wchar_t mod[MAX_PATH] = {};
        if (!GetModuleFileNameW(g_hInst, mod, MAX_PATH)) return {};
        std::wstring p(mod);
        size_t slash = p.find_last_of(L"\\/");
        if (slash != std::wstring::npos) p.resize(slash + 1);
        return p + L"chaski_keymap.json";
    }

    bool ReloadIfChanged() {
        ULONGLONG now = GetTickCount64();
        if (lastCheckTick != 0 && (now - lastCheckTick) < 600) return false;
        lastCheckTick = now;

        std::wstring path = GetKeymapPath();
        if (path.empty()) return false;
        WIN32_FILE_ATTRIBUTE_DATA fad = {};
        if (!GetFileAttributesExW(path.c_str(), GetFileExInfoStandard, &fad)) return false;
        if (fad.ftLastWriteTime.dwLowDateTime == lastWrite.dwLowDateTime &&
            fad.ftLastWriteTime.dwHighDateTime == lastWrite.dwHighDateTime) {
            return false;
        }
        lastWrite = fad.ftLastWriteTime;

        HANDLE h = CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                               nullptr, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, nullptr);
        if (h == INVALID_HANDLE_VALUE) return false;
        DWORD sz = GetFileSize(h, nullptr);
        std::string buf;
        if (sz > 0 && sz < 65536) {
            buf.resize(sz);
            DWORD nr = 0;
            ReadFile(h, &buf[0], sz, &nr, nullptr);
            buf.resize(nr);
        }
        CloseHandle(h);
        if (buf.empty()) return false;

        rawRevertVk              = (UINT)JsonGetInt(buf, "raw_revert_vk", VK_F5);
        return true;
    }
};

// ============================================================================
// 4. Direct2D + DirectWrite レンダラ基盤 + Per-Monitor DPI
// ============================================================================
class D2DHelper {
public:
    ID2D1Factory*         d2dFactory = nullptr;
    IDWriteFactory*       dwFactory  = nullptr;
    ID2D1DCRenderTarget*  dcRT       = nullptr;

    ~D2DHelper() { Release(); }

    bool EnsureInit() {
        if (!d2dFactory) {
            if (FAILED(D2D1CreateFactory(D2D1_FACTORY_TYPE_SINGLE_THREADED, &d2dFactory))) return false;
        }
        if (!dwFactory) {
            if (FAILED(DWriteCreateFactory(DWRITE_FACTORY_TYPE_SHARED, __uuidof(IDWriteFactory),
                                           reinterpret_cast<IUnknown**>(&dwFactory)))) return false;
        }
        if (!dcRT) {
            D2D1_RENDER_TARGET_PROPERTIES props = D2D1::RenderTargetProperties(
                D2D1_RENDER_TARGET_TYPE_DEFAULT,
                D2D1::PixelFormat(DXGI_FORMAT_B8G8R8A8_UNORM, D2D1_ALPHA_MODE_PREMULTIPLIED),
                96.0f, 96.0f,
                D2D1_RENDER_TARGET_USAGE_NONE,
                D2D1_FEATURE_LEVEL_DEFAULT
            );
            if (FAILED(d2dFactory->CreateDCRenderTarget(&props, &dcRT))) return false;
            dcRT->SetTextAntialiasMode(D2D1_TEXT_ANTIALIAS_MODE_GRAYSCALE);
        }
        return true;
    }

    void Release() {
        if (dcRT) { dcRT->Release(); dcRT = nullptr; }
        if (dwFactory) { dwFactory->Release(); dwFactory = nullptr; }
        if (d2dFactory) { d2dFactory->Release(); d2dFactory = nullptr; }
    }

    std::wstring m_fcP, m_fcF, m_fcR;   // v11: 解決済みのフォントのキャッシュ（毎回、システムのフォント一覧を引かない）
    std::wstring ResolveFontFamily(const std::wstring& primary, const std::wstring& fallback) {
        if (!m_fcR.empty() && m_fcP == primary && m_fcF == fallback) return m_fcR;
        std::wstring r = ResolveFontFamilyUncached(primary, fallback);
        m_fcP = primary; m_fcF = fallback; m_fcR = r;
        return r;
    }
    std::wstring ResolveFontFamilyUncached(const std::wstring& primary, const std::wstring& fallback) {
        if (!EnsureInit()) return L"Yu Gothic UI";
        IDWriteFontCollection* coll = nullptr;
        if (SUCCEEDED(dwFactory->GetSystemFontCollection(&coll, FALSE)) && coll) {
            const wchar_t* trials[] = {
                primary.c_str(),
                fallback.c_str(),
                L"M PLUS Rounded 1c",
                L"M PLUS 1",
                L"UD Digi Kyokasho NP-R",
                L"BIZ UDPGothic",
                L"Yu Gothic UI"
            };
            for (const wchar_t* name : trials) {
                if (!name || !name[0]) continue;
                UINT32 idx = 0;
                BOOL exists = FALSE;
                if (SUCCEEDED(coll->FindFamilyName(name, &idx, &exists)) && exists) {
                    std::wstring found(name);
                    coll->Release();
                    return found;
                }
            }
            coll->Release();
        }
        return L"Yu Gothic UI";
    }

    IDWriteTextFormat* CreateFormat(const std::wstring& family, int weight, float pxSize) {
        if (!EnsureInit()) return nullptr;
        DWRITE_FONT_WEIGHT fw = (DWRITE_FONT_WEIGHT)std::max(100, std::min(900, weight));
        IDWriteTextFormat* fmt = nullptr;
        if (FAILED(dwFactory->CreateTextFormat(
            family.c_str(), nullptr, fw, DWRITE_FONT_STYLE_NORMAL, DWRITE_FONT_STRETCH_NORMAL,
            pxSize, L"ja-jp", &fmt))) {
            return nullptr;
        }
        fmt->SetWordWrapping(DWRITE_WORD_WRAPPING_NO_WRAP);
        return fmt;
    }
};

static int GetPointDpi(POINT pt) {
    typedef HRESULT (WINAPI *PFN_GetDpiForMonitor)(HMONITOR, int, UINT*, UINT*);
    static bool s_loaded = false;
    static PFN_GetDpiForMonitor s_pfnGetDpiForMonitor = nullptr;
    if (!s_loaded) {
        s_loaded = true;
        HMODULE hShcore = LoadLibraryW(L"Shcore.dll");
        if (hShcore) {
            s_pfnGetDpiForMonitor = reinterpret_cast<PFN_GetDpiForMonitor>(
                GetProcAddress(hShcore, "GetDpiForMonitor")
            );
        }
    }
    if (s_pfnGetDpiForMonitor) {
        HMONITOR hMon = MonitorFromPoint(pt, MONITOR_DEFAULTTONEAREST);
        UINT dx = 96, dy = 96;
        if (hMon && SUCCEEDED(s_pfnGetDpiForMonitor(hMon, 0, &dx, &dy))) {
            if (dx >= 72 && dx <= 480) return (int)dx;
        }
    }
    HDC hdc = GetDC(nullptr);
    int dpi = hdc ? GetDeviceCaps(hdc, LOGPIXELSX) : 96;
    if (hdc) ReleaseDC(nullptr, hdc);
    return (dpi >= 72 && dpi <= 480) ? dpi : 96;
}

static bool PresentLayeredBitmap(HWND hwnd, int x, int y, int w, int h, HDC memDC) {
    POINT ptSrc = { 0, 0 };
    POINT ptDst = { x, y };
    SIZE sz = { w, h };
    BLENDFUNCTION bf = {};
    bf.BlendOp = AC_SRC_OVER;
    bf.SourceConstantAlpha = 255;
    bf.AlphaFormat = AC_SRC_ALPHA;
    SetWindowPos(hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW);
    return UpdateLayeredWindow(hwnd, nullptr, &ptDst, &sz, memDC, &ptSrc, 0, &bf, ULW_ALPHA) != FALSE;
}

// ============================================================================
// 5. 薄黒の独立影字オーバーレイ (GhostOverlay) & 未確定読みルビ (RubyOverlay)
// ============================================================================
static int SampleBackdropLuma(const RECT& rcCaret);   // 後ろで定義（背景の明るさ）
static bool SampleBackdropColor(const RECT& rcCaret, COLORREF* out);   // 後ろで定義（背景の色）

// R-169（旦那様の「付箋というイメージ」「付箋にすぎる　寄せるわけではない、何に似るかといえば付箋ということ」）:
// 影字の下の板を、淡いクリーム色の、角1pxの札にする。浮き・影・縁は付けない。
// 旦那様「濃い裏捲れ6px」（16:16）: 右下の角だけ、手前に捲れる。欠けた角の三角を、鏡写しにして札の内側に重ねる（裏は少し濃い色。頂点は内側）。
// 固定色なので、背景が一様でなくても斑にならない。色は設定（kageji_note_color／kageji_note_fold）で直せる。
static void DrawNote(D2DHelper& d2d, const ChaskiStyle& st, float l, float t, float r, float b, bool fold) {
    ID2D1SolidColorBrush* brFace = nullptr; ID2D1SolidColorBrush* brFlap = nullptr;
    d2d.dcRT->CreateSolidColorBrush(st.noteFace, &brFace);
    d2d.dcRT->CreateSolidColorBrush(st.noteFlap, &brFlap);
    // R-171: 捲れは札の高さに比例（noteFoldSize は高さ21pxのときのpx）。2〜12px、高さの45%まで
    float f = fold ? std::min(std::min(st.noteFoldSize * (b - t) / 21.0f, 12.0f), (b - t) * 0.45f) : 0.0f;
    ID2D1PathGeometry* geo = nullptr;
    if (brFace && f >= 2.0f && SUCCEEDED(d2d.d2dFactory->CreatePathGeometry(&geo)) && geo) {
        ID2D1GeometrySink* sink = nullptr;
        if (SUCCEEDED(geo->Open(&sink)) && sink) {   // 右下の角を斜めに欠いた四角
            sink->BeginFigure(D2D1::Point2F(l, t), D2D1_FIGURE_BEGIN_FILLED);
            sink->AddLine(D2D1::Point2F(r, t));
            sink->AddLine(D2D1::Point2F(r, b - f));
            sink->AddLine(D2D1::Point2F(r - f, b));
            sink->AddLine(D2D1::Point2F(l, b));
            sink->EndFigure(D2D1_FIGURE_END_CLOSED);
            sink->Close(); sink->Release();
            d2d.dcRT->FillGeometry(geo, brFace);
            ID2D1PathGeometry* g2 = nullptr;   // 裏（欠いた三角の鏡写し。頂点は内側）
            if (brFlap && SUCCEEDED(d2d.d2dFactory->CreatePathGeometry(&g2)) && g2) {
                ID2D1GeometrySink* s2 = nullptr;
                if (SUCCEEDED(g2->Open(&s2)) && s2) {
                    s2->BeginFigure(D2D1::Point2F(r - f, b), D2D1_FIGURE_BEGIN_FILLED);
                    s2->AddLine(D2D1::Point2F(r, b - f));
                    s2->AddLine(D2D1::Point2F(r - f, b - f));
                    s2->EndFigure(D2D1_FIGURE_END_CLOSED);
                    s2->Close(); s2->Release();
                    d2d.dcRT->FillGeometry(g2, brFlap);
                }
                g2->Release();
            }
        }
        geo->Release();
    } else if (brFace) {
        d2d.dcRT->FillRoundedRectangle(D2D1::RoundedRect(D2D1::RectF(l, t, r, b), 1.0f, 1.0f), brFace);
    }
    if (brFace) brFace->Release();
    if (brFlap) brFlap->Release();
}

class GhostOverlay {
public:
    HWND m_hwnd = nullptr;

    ~GhostOverlay() { Destroy(); }

    bool EnsureCreated() {
        if (m_hwnd && IsWindow(m_hwnd)) return true;
        static const wchar_t* CLS = L"ChaskiV7GhostOverlay";
        static bool regged = false;
        if (!regged) {
            WNDCLASSEXW wc = {};
            wc.cbSize = sizeof(wc);
            wc.lpfnWndProc = DefWindowProcW;
            wc.hInstance = g_hInst;
            wc.lpszClassName = CLS;
            RegisterClassExW(&wc);
            regged = true;
        }
        m_hwnd = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            CLS, L"", WS_POPUP,
            0, 0, 1, 1, nullptr, nullptr, g_hInst, nullptr
        );
        return m_hwnd != nullptr;
    }

    void Hide() {
        if (m_hwnd && IsWindow(m_hwnd)) ShowWindow(m_hwnd, SW_HIDE);
    }

    void Destroy() {
        if (m_hwnd && IsWindow(m_hwnd)) DestroyWindow(m_hwnd);
        m_hwnd = nullptr;
    }

    // R-121（2026-12-07、旦那様の決定: 影字の折り返しは案1）: 入力枠の右端を越える影字を、枠の左端から次の行へ折り返す。
    // 折り返せないとき（1行だけの入力欄、枠が取れない、行の余白がない）は、右端で切って「…」にする（案2）。最大3行。
    // R-170: 影字の底を、本文の字の底に揃える。boxRelCaretTop = 枠の上端からキャレット矩形の上端までの距離。
    // 本文の底の推定 = キャレット矩形の下端 − 高さ×ghostDescentPct%。負なら従来（枠の中央）。
    static float BaselineAlignedY(const ChaskiStyle& st, IDWriteTextLayout* l, float boxRelCaretTop, int caretH,
                                  float rowTop, float rowH, float textH) {
        float yCenter = rowTop + std::max(0.0f, (rowH - textH) * 0.5f);
        if (st.ghostDescentPct < 0 || !l || caretH < 8) return yCenter;
        UINT32 n = 0; l->GetLineMetrics(nullptr, 0, &n);
        if (n == 0) return yCenter;
        std::vector<DWRITE_LINE_METRICS> lm(n);
        if (FAILED(l->GetLineMetrics(lm.data(), n, &n)) || n == 0) return yCenter;
        float target = rowTop + boxRelCaretTop + caretH * (1.0f - st.ghostDescentPct / 100.0f);
        float y = target - lm[0].baseline;
        float lo = rowTop, hi = rowTop + std::max(0.0f, rowH - textH);
        return std::min(std::max(y, lo - 3.0f), hi + 3.0f);
    }

    bool ShowWrapped(D2DHelper& d2d, const ChaskiStyle& st, RECT rcCaret, const std::wstring& text, bool isReplace,
                     D2D1_COLOR_F gText, D2D1_COLOR_F gDiv, IDWriteTextFormat* fmt, IDWriteTextLayout* layout,
                     const DWRITE_TEXT_METRICS& tm, float pxSize, const RECT& fr, bool allowWrap, bool over = false, float rightW = 0.0f) {
        int caretH = rcCaret.bottom - rcCaret.top;
        float divLead = pxSize * (isReplace ? 0.60f : 0.10f), padR = pxSize * 0.30f;   // R-171: 字の大きさに比例
        int lineH = std::max(caretH, (int)std::ceil(tm.height * 1.05f));
        float firstW = (float)(fr.right - (rcCaret.right + 1)) - 4.0f - divLead - padR;
        if (firstW < 0.0f) firstW = 0.0f;
        auto prefW = [&](UINT32 i) -> float {
            FLOAT x = 0, y = 0; DWRITE_HIT_TEST_METRICS m = {};
            layout->HitTestTextPosition(i, FALSE, &x, &y, &m);
            return x;
        };
        auto measure = [&](const std::wstring& t) -> float {
            IDWriteTextLayout* l = nullptr; float wv = 0;
            if (SUCCEEDED(d2d.dwFactory->CreateTextLayout(t.c_str(), (UINT32)t.size(), fmt, 1600.0f, 140.0f, &l)) && l) {
                DWRITE_TEXT_METRICS m = {}; l->GetMetrics(&m); wv = m.widthIncludingTrailingWhitespace; l->Release();
            }
            return wv;
        };
        UINT32 len = (UINT32)text.size();
        UINT32 k = 0;
        for (int i = (int)len; i >= 0; --i) { if (prefW((UINT32)i) <= firstW) { k = (UINT32)i; break; } }
        if (k > 0 && k < len && IS_LOW_SURROGATE(text[k])) --k;

        int extra = 0;
        if (allowWrap && (fr.bottom - fr.top) >= (int)(lineH * 1.6f)) {
            extra = std::max(0, std::min(2, (int)(fr.bottom - rcCaret.bottom) / std::max(1, lineH)));
        }
        std::wstring line1, rest;
        float margin = std::max(4.0f, pxSize * 0.5f);
        float restW = (float)(fr.right - fr.left) - margin - padR;
        std::vector<std::wstring> restLines;
        if (extra > 0 && restW > pxSize * 2) {
            line1 = text.substr(0, k);
            rest = text.substr(k);
            // 続きを、枠の幅で、字ごとに折る。extra 行に収まらない分は、最後の行の末尾を「…」に
            for (int tries = 0; tries < 6; ++tries) {
                IDWriteTextLayout* l2 = nullptr;
                if (FAILED(d2d.dwFactory->CreateTextLayout(rest.c_str(), (UINT32)rest.size(), fmt, restW, 600.0f, &l2)) || !l2) break;
                l2->SetWordWrapping(DWRITE_WORD_WRAPPING_CHARACTER);
                UINT32 nl = 0;
                l2->GetLineMetrics(nullptr, 0, &nl);
                std::vector<DWRITE_LINE_METRICS> lm(nl);
                if (nl) l2->GetLineMetrics(lm.data(), nl, &nl);
                l2->Release();
                if ((int)nl <= extra) {
                    UINT32 pos = 0;
                    for (UINT32 li = 0; li < nl; ++li) { restLines.push_back(rest.substr(pos, lm[li].length)); pos += lm[li].length; }
                    break;
                }
                UINT32 keep = 0;
                for (int li = 0; li < extra; ++li) keep += lm[li].length;
                if (keep > 1) keep -= 1;
                rest = rest.substr(0, keep) + L"\u2026";
            }
            if (restLines.empty() && !rest.empty()) restLines.push_back(rest);
        } else {
            // 案2: 右端で切って「…」
            float ellW = measure(L"\u2026");
            int i = (int)k;
            for (; i > 0; --i) { if (prefW((UINT32)i) + ellW <= firstW) break; }
            if (i < (int)len || (UINT32)i < k) line1 = text.substr(0, (size_t)i) + L"\u2026";
            else line1 = text;
            if (k >= len) line1 = text;
        }
        bool wrapped = !restLines.empty();
        int nLines = 1 + (int)restLines.size();
        int x0 = wrapped ? fr.left : (rcCaret.right + 1);
        int offX1 = (rcCaret.right + 1) - x0;
        float line1W = measure(line1);
        int w = wrapped ? std::max(8, (int)(fr.right - fr.left)) : std::max(8, (int)std::ceil(divLead + line1W + padR));
        if (over && !wrapped) {   // R-169: 右の文字の長さぶんまで、板を伸ばす（枠の右端まで）
            int need = (int)std::ceil(std::max(divLead + line1W + padR, rightW + padR));
            int room = (int)fr.right - (rcCaret.right + 1);
            w = std::max(w, std::min(need, std::max(8, room)));
        }
        int h = lineH * nLines;
        BITMAPINFO bmi = {};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = w; bmi.bmiHeader.biHeight = -h;
        bmi.bmiHeader.biPlanes = 1; bmi.bmiHeader.biBitCount = 32; bmi.bmiHeader.biCompression = BI_RGB;
        void* bits = nullptr;
        HDC scrDC = GetDC(nullptr);
        HDC memDC = CreateCompatibleDC(scrDC);
        HBITMAP hbm = CreateDIBSection(scrDC, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
        if (hbm && memDC) {
            HGDIOBJ oldBm = SelectObject(memDC, hbm);
            std::memset(bits, 0, (size_t)w * (size_t)h * 4);
            RECT rcBind = { 0, 0, w, h };
            if (SUCCEEDED(d2d.dcRT->BindDC(memDC, &rcBind))) {
                d2d.dcRT->BeginDraw();
                d2d.dcRT->Clear(D2D1::ColorF(0, 0, 0, 0));
                if (over) {   // R-169: 折り返しにも、付箋（行ごと。折り返しは最後の行の右下）
                    float w0 = wrapped ? (float)w - (float)offX1 : (float)w;
                    int nR = (int)restLines.size();
                    DrawNote(d2d, st, (float)offX1, 0.0f, (float)offX1 + w0, (float)lineH, nR == 0);
                    for (int li = 0; li < nR; ++li)
                        DrawNote(d2d, st, 0.0f, (float)((li + 1) * lineH), margin + measure(restLines[li]) + padR, (float)((li + 2) * lineH), li == nR - 1);
                    gText.a = std::min(1.0f, gText.a * 1.6f);
                }
                ID2D1SolidColorBrush* brText = nullptr; ID2D1SolidColorBrush* brDiv = nullptr;
                d2d.dcRT->CreateSolidColorBrush(gText, &brText);
                d2d.dcRT->CreateSolidColorBrush(gDiv, &brDiv);
                float relTop1 = (float)((lineH - caretH) / 2);
                auto drawLine = [&](const std::wstring& t, float x, int row) {
                    IDWriteTextLayout* l = nullptr;
                    if (t.empty() || FAILED(d2d.dwFactory->CreateTextLayout(t.c_str(), (UINT32)t.size(), fmt, 1600.0f, 140.0f, &l)) || !l) return;
                    DWRITE_TEXT_METRICS m = {}; l->GetMetrics(&m);
                    float y = BaselineAlignedY(st, l, relTop1, caretH, (float)(row * lineH), (float)lineH, m.height);
                    if (brText) d2d.dcRT->DrawTextLayout(D2D1::Point2F(x, y), l, brText);
                    l->Release();
                };
                if (isReplace && brDiv && !over) {   // R-169: 札があるときは、仕切りの棒は要らない（旦那様）
                    float lineX = offX1 + 5.5f, padV = std::max(2.0f, lineH * 0.16f);
                    d2d.dcRT->DrawLine(D2D1::Point2F(lineX, padV), D2D1::Point2F(lineX, lineH - padV), brDiv, 1.0f);
                }
                drawLine(line1, offX1 + divLead, 0);
                for (int li = 0; li < (int)restLines.size(); ++li) drawLine(restLines[li], margin, li + 1);
                if (brText) brText->Release();
                if (brDiv) brDiv->Release();
                HRESULT hrEnd = d2d.dcRT->EndDraw();
                if (hrEnd == D2DERR_RECREATE_TARGET) d2d.Release();
            }
            int posX = x0;
            int posY = rcCaret.top + (caretH - lineH) / 2;
            HMONITOR hMon = MonitorFromPoint({ rcCaret.right, rcCaret.top }, MONITOR_DEFAULTTONEAREST);
            MONITORINFO mi = { sizeof(mi) };
            if (GetMonitorInfoW(hMon, &mi)) {
                if (posY < mi.rcWork.top) posY = mi.rcWork.top;
                if (posY + h > mi.rcWork.bottom) posY = mi.rcWork.bottom - h;
            }
            PresentLayeredBitmap(m_hwnd, posX, posY, w, h, memDC);
            SelectObject(memDC, oldBm);
        }
        if (hbm) DeleteObject(hbm);
        if (memDC) DeleteDC(memDC);
        if (scrDC) ReleaseDC(nullptr, scrDC);
        return true;
    }

    void Show(D2DHelper& d2d, const ChaskiStyle& st, RECT rcCaret, const std::wstring& text, bool isReplace, bool isVertical = false, bool over = false, const RECT* frame = nullptr, const std::wstring& rightText = L"") {
        if (st.ghostPlate == 0) over = false; else if (st.ghostPlate == 2) over = true;   // R-169: 常板
        // v11: 影字は、本文と同じ字の透過だけ（背景が暗ければ明るい字、明るければ暗い字の約32%）
        D2D1_COLOR_F gText = st.ghostColor, gDiv = st.dividerColor;
        if (st.ghostAutoTheme) {
            int lum = SampleBackdropLuma(rcCaret);
            if (lum >= 0 && lum < 128) { gText = D2D1::ColorF(0.90f, 0.90f, 0.90f, 0.34f); gDiv = D2D1::ColorF(0.90f, 0.90f, 0.90f, 0.30f); }
            else if (lum >= 128)       { gText = D2D1::ColorF(0.13f, 0.13f, 0.13f, 0.34f); gDiv = D2D1::ColorF(0.13f, 0.13f, 0.13f, 0.30f); }
        }
        if (text.empty()) { Hide(); return; }
        if (over) { gText = st.noteText; gDiv = st.noteText; gDiv.a *= 0.8f; }   // 札はクリーム色なので、影字は、背景の明暗によらず、暗い字
        if (!EnsureCreated() || !d2d.EnsureInit()) return;

        int dpi = GetPointDpi({ rcCaret.right, rcCaret.top });
        float pxSize = st.ghostSizePt * (dpi / 72.0f);
        int caretH = rcCaret.bottom - rcCaret.top;
        if (caretH >= 8) {   // R-171（改）: 本文（キャレット高さの0.8倍）に寄せるが、設定の大きさと混ぜる（札を入れる前の「いい感じ」の式）。極端な高さは 12〜56px に丸める
            float targetPx = std::min(std::max(caretH, 12), 56) * 0.80f;
            pxSize = 0.55f * pxSize + 0.45f * targetPx;
        }

        std::wstring fam = d2d.ResolveFontFamily(st.ghostFont, st.ghostFallback);
        IDWriteTextFormat* fmt = d2d.CreateFormat(fam, st.ghostWeight, pxSize);
        if (!fmt) return;

        IDWriteTextLayout* layout = nullptr;
        if (FAILED(d2d.dwFactory->CreateTextLayout(text.c_str(), (UINT32)text.size(), fmt, 1600.0f, 140.0f, &layout))) {
            fmt->Release();
            return;
        }
        DWRITE_TEXT_METRICS tm = {};
        layout->GetMetrics(&tm);

        float divLead = pxSize * (isReplace ? 0.60f : 0.10f), padR = pxSize * 0.30f;   // R-171: 字の大きさに比例
        if (!isVertical) {
            // R-121: 影字が、入力枠の右端（枠が取れないときは、作業領域の右端）を越えるなら、折り返す／切る
            RECT fr = {};
            bool frOk = false, allowWrap = false;
            if (frame && (frame->right - frame->left) > 60 && (frame->bottom - frame->top) > 8 &&
                rcCaret.right >= frame->left && rcCaret.right <= frame->right + 2) {
                fr = *frame; frOk = true; allowWrap = true;
            } else {
                HMONITOR hM = MonitorFromPoint({ rcCaret.right, rcCaret.top }, MONITOR_DEFAULTTONEAREST);
                MONITORINFO mi2 = { sizeof(mi2) };
                if (GetMonitorInfoW(hM, &mi2)) { fr = mi2.rcWork; frOk = true; }
            }
            if (frOk && (float)(rcCaret.right + 1) + divLead + tm.widthIncludingTrailingWhitespace + padR > (float)fr.right - 4.0f) {
                float rightW = 0.0f;
                if (over && !rightText.empty()) {
                    IDWriteTextLayout* lr = nullptr;
                    if (SUCCEEDED(d2d.dwFactory->CreateTextLayout(rightText.c_str(), (UINT32)rightText.size(), fmt, 1600.0f, 140.0f, &lr)) && lr) {
                        DWRITE_TEXT_METRICS mr = {}; lr->GetMetrics(&mr); rightW = mr.widthIncludingTrailingWhitespace * 1.15f; lr->Release();
                    }
                }
                bool done = ShowWrapped(d2d, st, rcCaret, text, isReplace, gText, gDiv, fmt, layout, tm, pxSize, fr, allowWrap, over, rightW);
                layout->Release();
                fmt->Release();
                if (done) return;
                return;
            }
        }
        int w = std::max(8, (int)std::ceil(divLead + tm.widthIncludingTrailingWhitespace + padR));
        if (over && !rightText.empty() && !isVertical) {   // R-169: 右の既存の文字の長さぶんまで、板を伸ばす（概算。枠・作業領域の右端まで）
            IDWriteTextLayout* lr = nullptr;
            if (SUCCEEDED(d2d.dwFactory->CreateTextLayout(rightText.c_str(), (UINT32)rightText.size(), fmt, 1600.0f, 140.0f, &lr)) && lr) {
                DWRITE_TEXT_METRICS mr = {}; lr->GetMetrics(&mr);
                int need = (int)std::ceil(mr.widthIncludingTrailingWhitespace * 1.15f + padR);
                int room = (frame && (frame->right - frame->left) > 60 && rcCaret.right <= frame->right + 2) ? (int)frame->right - (rcCaret.right + 1) : need;
                w = std::max(w, std::min(need, std::max(8, room)));
                lr->Release();
            }
        }
        int h = std::max(caretH, (int)std::ceil(tm.height * 1.15f));

        BITMAPINFO bmi = {};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = w;
        bmi.bmiHeader.biHeight = -h;
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB;

        void* bits = nullptr;
        HDC scrDC = GetDC(nullptr);
        HDC memDC = CreateCompatibleDC(scrDC);
        HBITMAP hbm = CreateDIBSection(scrDC, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
        if (hbm && memDC) {
            HGDIOBJ oldBm = SelectObject(memDC, hbm);
            std::memset(bits, 0, (size_t)w * (size_t)h * 4);

            RECT rcBind = { 0, 0, w, h };
            if (SUCCEEDED(d2d.dcRT->BindDC(memDC, &rcBind))) {
                d2d.dcRT->BeginDraw();
                d2d.dcRT->Clear(D2D1::ColorF(0, 0, 0, 0));
                if (over) {
                    // R-169: 下に文字がある（または常板）: 台の色の付箋で、下の文字を隠す。影字は、少し濃くして読めるようにする
                    DrawNote(d2d, st, 0.0f, 0.0f, (float)w, (float)h, true);
                    gText.a = std::min(1.0f, gText.a * 1.6f);
                }

                float textY = BaselineAlignedY(st, layout, (float)((h - caretH) / 2), caretH, 0.0f, (float)h, tm.height);

                if (isReplace && !over) {   // R-169: 札があるときは、仕切りの棒は要らない
                    ID2D1SolidColorBrush* brDiv = nullptr;
                    if (SUCCEEDED(d2d.dcRT->CreateSolidColorBrush(gDiv, &brDiv))) {
                        float lineX = 5.5f;
                        float padV = std::max(2.0f, h * 0.16f);
                        d2d.dcRT->DrawLine(D2D1::Point2F(lineX, padV), D2D1::Point2F(lineX, h - padV), brDiv, 1.0f);
                        brDiv->Release();
                    }
                }

                ID2D1SolidColorBrush* brText = nullptr;
                if (SUCCEEDED(d2d.dcRT->CreateSolidColorBrush(gText, &brText))) {
                    d2d.dcRT->DrawTextLayout(D2D1::Point2F(divLead, textY), layout, brText);
                    brText->Release();
                }

                HRESULT hrEnd = d2d.dcRT->EndDraw();
                if (hrEnd == D2DERR_RECREATE_TARGET) d2d.Release();
            }

            int posX = isVertical ? rcCaret.left : (rcCaret.right + 1);
            int posY = isVertical ? (rcCaret.bottom + 2) : (rcCaret.top + (caretH - h) / 2);
            HMONITOR hMon = MonitorFromPoint({ rcCaret.right, rcCaret.top }, MONITOR_DEFAULTTONEAREST);
            MONITORINFO mi = { sizeof(mi) };
            if (GetMonitorInfoW(hMon, &mi)) {
                if (posX + w > mi.rcWork.right) posX = std::max((int)mi.rcWork.left, (int)mi.rcWork.right - w - 4);
                if (posY < mi.rcWork.top) posY = mi.rcWork.top;
                if (posY + h > mi.rcWork.bottom) posY = mi.rcWork.bottom - h;
            }
            PresentLayeredBitmap(m_hwnd, posX, posY, w, h, memDC);

            SelectObject(memDC, oldBm);
        }
        if (hbm) DeleteObject(hbm);
        if (memDC) DeleteDC(memDC);
        if (scrDC) ReleaseDC(nullptr, scrDC);
        layout->Release();
        fmt->Release();
    }
};

class RubyOverlay {
public:
    HWND m_hwnd = nullptr;

    ~RubyOverlay() { Destroy(); }

    bool EnsureCreated() {
        if (m_hwnd && IsWindow(m_hwnd)) return true;
        static const wchar_t* CLS = L"ChaskiV7RubyOverlay";
        static bool regged = false;
        if (!regged) {
            WNDCLASSEXW wc = {};
            wc.cbSize = sizeof(wc);
            wc.lpfnWndProc = DefWindowProcW;
            wc.hInstance = g_hInst;
            wc.lpszClassName = CLS;
            RegisterClassExW(&wc);
            regged = true;
        }
        m_hwnd = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            CLS, L"", WS_POPUP,
            0, 0, 1, 1, nullptr, nullptr, g_hInst, nullptr
        );
        return m_hwnd != nullptr;
    }

    void Hide() {
        if (m_hwnd && IsWindow(m_hwnd)) ShowWindow(m_hwnd, SW_HIDE);
    }

    void Destroy() {
        if (m_hwnd && IsWindow(m_hwnd)) DestroyWindow(m_hwnd);
        m_hwnd = nullptr;
    }

    void Show(D2DHelper& d2d, const ChaskiStyle& st, RECT rcCompStart, const std::wstring& rubyText, bool forceShow = false) {
        if ((!st.showLiveRuby && !forceShow) || rubyText.empty()) { Hide(); return; }
        if (!EnsureCreated() || !d2d.EnsureInit()) return;

        int dpi = GetPointDpi({ rcCompStart.left, rcCompStart.top });
        float pxSize = 8.4f * (dpi / 72.0f);
        std::wstring fam = d2d.ResolveFontFamily(st.ghostFont, st.ghostFallback);
        IDWriteTextFormat* fmt = d2d.CreateFormat(fam, 300, pxSize);
        if (!fmt) return;

        IDWriteTextLayout* layout = nullptr;
        if (FAILED(d2d.dwFactory->CreateTextLayout(rubyText.c_str(), (UINT32)rubyText.size(), fmt, 640.0f, 40.0f, &layout))) {
            fmt->Release();
            return;
        }
        DWRITE_TEXT_METRICS tm = {};
        layout->GetMetrics(&tm);

        int w = std::max(12, (int)std::ceil(tm.widthIncludingTrailingWhitespace + 10.0f));
        int h = std::max(12, (int)std::ceil(tm.height + 4.0f));

        BITMAPINFO bmi = {};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = w;
        bmi.bmiHeader.biHeight = -h;
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB;

        void* bits = nullptr;
        HDC scrDC = GetDC(nullptr);
        HDC memDC = CreateCompatibleDC(scrDC);
        HBITMAP hbm = CreateDIBSection(scrDC, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
        if (hbm && memDC) {
            HGDIOBJ oldBm = SelectObject(memDC, hbm);
            std::memset(bits, 0, (size_t)w * (size_t)h * 4);
            RECT rcBind = { 0, 0, w, h };
            if (SUCCEEDED(d2d.dcRT->BindDC(memDC, &rcBind))) {
                d2d.dcRT->BeginDraw();
                d2d.dcRT->Clear(D2D1::ColorF(0, 0, 0, 0));

                D2D1_COLOR_F bgC = st.candBgColor;
                bgC.a = std::min(bgC.a, 0.86f);
                ID2D1SolidColorBrush* brBg = nullptr;
                ID2D1SolidColorBrush* brTxt = nullptr;
                if (SUCCEEDED(d2d.dcRT->CreateSolidColorBrush(bgC, &brBg))) {
                    D2D1_ROUNDED_RECT rr = D2D1::RoundedRect(D2D1::RectF(0.0f, 0.0f, (float)w, (float)h), 4.0f, 4.0f);   // 2026-12-15: 角丸4px（見た目の規定）
                    d2d.dcRT->FillRoundedRectangle(rr, brBg);
                    brBg->Release();
                }
                if (SUCCEEDED(d2d.dcRT->CreateSolidColorBrush(st.ghostColor, &brTxt))) {
                    d2d.dcRT->DrawTextLayout(D2D1::Point2F(5.0f, 1.5f), layout, brTxt);
                    brTxt->Release();
                }
                if (d2d.dcRT->EndDraw() == D2DERR_RECREATE_TARGET) d2d.Release();
            }

            int posX = rcCompStart.left;
            int posY = rcCompStart.top - h - 2;
            HMONITOR hMon = MonitorFromPoint({ rcCompStart.left, rcCompStart.top }, MONITOR_DEFAULTTONEAREST);
            MONITORINFO mi = { sizeof(mi) };
            if (GetMonitorInfoW(hMon, &mi)) {
                if (posX + w > mi.rcWork.right) posX = std::max((int)mi.rcWork.left, (int)mi.rcWork.right - w - 4);
                if (posY < mi.rcWork.top) posY = rcCompStart.bottom + 2;
            }
            PresentLayeredBitmap(m_hwnd, posX, posY, w, h, memDC);
            SelectObject(memDC, oldBm);
        }
        if (hbm) DeleteObject(hbm);
        if (memDC) DeleteDC(memDC);
        if (scrDC) ReleaseDC(nullptr, scrDC);
        layout->Release();
        fmt->Release();
    }
};

// ============================================================================
// 6. 極簡素な縦連ねウィンドウ (CandWindow) — 注釈表示 + 右クリック先頭固定メニュー
// ============================================================================
// v11: キャレットの左の行の画素から、背景の明るさ(0〜255)の中央値を見る。取れなければ -1。
// v11: キャレットの左の1行ぶんの画素を、1回の BitBlt でまとめて読む（GetPixel を何度も呼ぶと、画面の合成を待って、1回10〜20msかかるため）。
static bool SampleRowPixels(const RECT& rcCaret, std::vector<COLORREF>& out) {
    int y = (rcCaret.top + rcCaret.bottom) / 2;
    int w = 96;
    int x0 = rcCaret.left - 6 - w;
    if (x0 < 0) { w += x0; x0 = 0; }
    if (w < 8) return false;
    HDC dc = GetDC(nullptr);
    if (!dc) return false;
    HDC mem = CreateCompatibleDC(dc);
    BITMAPINFO bmi = {};
    bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
    bmi.bmiHeader.biWidth = w;
    bmi.bmiHeader.biHeight = -1;
    bmi.bmiHeader.biPlanes = 1;
    bmi.bmiHeader.biBitCount = 32;
    bmi.bmiHeader.biCompression = BI_RGB;
    void* bits = nullptr;
    HBITMAP hbm = mem ? CreateDIBSection(dc, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0) : nullptr;
    bool ok = false;
    if (hbm && bits) {
        HGDIOBJ old = SelectObject(mem, hbm);
        if (BitBlt(mem, 0, 0, w, 1, dc, x0, y, SRCCOPY)) {
            const BYTE* p = static_cast<const BYTE*>(bits);
            for (int i = 0; i < w; i += 4) {   // 4画素おきに見る
                out.push_back(RGB(p[i * 4 + 2], p[i * 4 + 1], p[i * 4 + 0]));
            }
            ok = out.size() >= 3;
        }
        SelectObject(mem, old);
    }
    if (hbm) DeleteObject(hbm);
    if (mem) DeleteDC(mem);
    ReleaseDC(nullptr, dc);
    return ok;
}

static int SampleBackdropLuma(const RECT& rcCaret) {
    // v11: 同じ行で1.5秒以内なら、前回の結果を使う
    static ULONGLONG s_tick = 0; static LONG s_y = -99999; static int s_lum = -1;
    ULONGLONG now = GetTickCount64();
    LONG yy = (rcCaret.top + rcCaret.bottom) / 2;
    if (s_tick && now - s_tick < 1500 && std::abs(yy - s_y) < 6) return s_lum;
    std::vector<COLORREF> px;
    if (!SampleRowPixels(rcCaret, px)) return -1;
    std::vector<int> v;
    for (COLORREF c : px) v.push_back((int)(0.299 * GetRValue(c) + 0.587 * GetGValue(c) + 0.114 * GetBValue(c)));
    std::sort(v.begin(), v.end());
    s_tick = now; s_y = yy; s_lum = v[v.size() / 2];
    return s_lum;
}

// v11: キャレットの左の行の画素から、背景色（各色の中央値）を取る。
static bool SampleBackdropColor(const RECT& rcCaret, COLORREF* out) {
    static ULONGLONG s_tick = 0; static LONG s_y = -99999; static COLORREF s_c = 0;
    ULONGLONG now = GetTickCount64();
    LONG yy = (rcCaret.top + rcCaret.bottom) / 2;
    if (s_tick && now - s_tick < 1500 && std::abs(yy - s_y) < 6) { *out = s_c; return true; }
    std::vector<COLORREF> px;
    if (!SampleRowPixels(rcCaret, px)) return false;
    std::vector<int> r, g, b;
    for (COLORREF c : px) { r.push_back(GetRValue(c)); g.push_back(GetGValue(c)); b.push_back(GetBValue(c)); }
    std::sort(r.begin(), r.end()); std::sort(g.begin(), g.end()); std::sort(b.begin(), b.end());
    *out = RGB(r[r.size() / 2], g[g.size() / 2], b[b.size() / 2]);
    s_tick = now; s_y = yy; s_c = *out;
    return true;
}

class CandWindow {
public:
    typedef void (*PickCallback)(void* ctx, int rowIdx);
    typedef void (*CtxMenuCallback)(void* ctx, int rowIdx, int actionId); // 1=pin, 2=unpin, 3=forget
    typedef void (*WheelCallback)(void* ctx, int delta);

    HWND m_hwnd = nullptr;
    int m_rowHeight = 26;
    int m_topPad = 4;
    int m_meterOff = 0;   // R-120: 上端のメーターの分だけ、候補の行が下へずれる
    int m_rowCount = 0;
    PickCallback m_pickCb = nullptr;
    CtxMenuCallback m_ctxMenuCb = nullptr;
    WheelCallback m_wheelCb = nullptr;
    void* m_pickCtx = nullptr;

    ~CandWindow() { Destroy(); }

    static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
        CandWindow* self = reinterpret_cast<CandWindow*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
        if (msg == WM_MOUSEACTIVATE) return MA_NOACTIVATE;
        if (msg == WM_MOUSEWHEEL && self && self->m_wheelCb && self->m_rowCount > 0) {
            int delta = GET_WHEEL_DELTA_WPARAM(wp);
            if (delta != 0) self->m_wheelCb(self->m_pickCtx, delta);
            return 0;
        }
        if (msg == WM_LBUTTONDOWN && self && self->m_pickCb && self->m_rowCount > 0) {
            int y = (short)HIWORD(lp);
            int idx = (y - self->m_topPad - self->m_meterOff) / std::max(1, self->m_rowHeight);
            if (idx >= 0 && idx < self->m_rowCount) {
                self->m_pickCb(self->m_pickCtx, idx);
            }
            return 0;
        }
        if (msg == WM_RBUTTONUP && self && self->m_ctxMenuCb && self->m_rowCount > 0) {
            int y = (short)HIWORD(lp);
            int idx = (y - self->m_topPad - self->m_meterOff) / std::max(1, self->m_rowHeight);
            if (idx >= 0 && idx < self->m_rowCount) {
                HMENU hm = CreatePopupMenu();
                if (hm) {
                    AppendMenuW(hm, MF_STRING, 1, L"この候補を先頭に固定");
                    AppendMenuW(hm, MF_STRING, 2, L"先頭固定を解除");
                    AppendMenuW(hm, MF_SEPARATOR, 0, nullptr);
                    AppendMenuW(hm, MF_STRING, 3, L"履歴・予測から削除");
                    POINT pt = {};
                    GetCursorPos(&pt);
                    UINT cmd = TrackPopupMenuEx(hm, TPM_RETURNCMD | TPM_NONOTIFY | TPM_LEFTALIGN | TPM_TOPALIGN,
                                                pt.x, pt.y, hwnd, nullptr);
                    DestroyMenu(hm);
                    if (cmd >= 1 && cmd <= 3) {
                        self->m_ctxMenuCb(self->m_pickCtx, idx, (int)cmd);
                    }
                }
            }
            return 0;
        }
        return DefWindowProcW(hwnd, msg, wp, lp);
    }

    bool EnsureCreated() {
        if (m_hwnd && IsWindow(m_hwnd)) return true;
        static const wchar_t* CLS = L"ChaskiV7CandWindow";
        static bool regged = false;
        if (!regged) {
            WNDCLASSEXW wc = {};
            wc.cbSize = sizeof(wc);
            wc.lpfnWndProc = WndProc;
            wc.hInstance = g_hInst;
            wc.hCursor = LoadCursorW(nullptr, IDC_ARROW);
            wc.lpszClassName = CLS;
            RegisterClassExW(&wc);
            regged = true;
        }
        m_hwnd = CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
            CLS, L"", WS_POPUP,
            0, 0, 1, 1, nullptr, nullptr, g_hInst, nullptr
        );
        if (m_hwnd) SetWindowLongPtrW(m_hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(this));
        return m_hwnd != nullptr;
    }

    void Hide() {
        m_rowCount = 0;
        if (m_hwnd && IsWindow(m_hwnd)) ShowWindow(m_hwnd, SW_HIDE);
    }

    void Destroy() {
        if (m_hwnd && IsWindow(m_hwnd)) DestroyWindow(m_hwnd);
        m_hwnd = nullptr;
    }

    void Show(
        D2DHelper& d2d,
        const ChaskiStyle& st,
        RECT rcCaret,
        const std::vector<std::wstring>& cands,
        const std::vector<std::wstring>& descs,
        bool showNums,
        int selIdx,
        int pageCur,
        int pageTotal,
        bool isVertical = false
    ) {
        if (cands.empty()) { Hide(); return; }
        if (!EnsureCreated() || !d2d.EnsureInit()) return;

        int dpi = GetPointDpi({ rcCaret.left, rcCaret.bottom });
        float pxSize = st.candSizePt * (dpi / 72.0f);
        float numPxSize = pxSize * 0.80f;

        // v11: 背景に合わせた色。暗い背景は明るい文字＋黒の薄いベール、明るい背景は暗い文字＋白の薄いベール。
        D2D1_COLOR_F colText = st.candTextColor, colSel = st.candSelText, colNum = st.candNumColor;
        D2D1_COLOR_F colBg = st.candBgColor, colSelBg = st.candSelBg, colAccent = st.candAccent;
        if (st.candAutoTheme) {
            int lum = SampleBackdropLuma(rcCaret);
            if (lum >= 0 && lum < 128) {
                colText = D2D1::ColorF(0.82f, 0.82f, 0.82f, 1.0f); colSel = D2D1::ColorF(1.0f, 1.0f, 1.0f, 1.0f);
                colNum = D2D1::ColorF(0.66f, 0.66f, 0.66f, 1.0f);  colBg = D2D1::ColorF(0.0f, 0.0f, 0.0f, 0.38f);
                colSelBg = D2D1::ColorF(1.0f, 1.0f, 1.0f, 0.0f);    colAccent = D2D1::ColorF(0.9f, 0.9f, 0.9f, 0.8f);
            } else if (lum >= 128) {
                colText = D2D1::ColorF(0.32f, 0.32f, 0.32f, 1.0f); colSel = D2D1::ColorF(0.04f, 0.04f, 0.04f, 1.0f);
                colNum = D2D1::ColorF(0.48f, 0.48f, 0.48f, 1.0f);  colBg = D2D1::ColorF(1.0f, 1.0f, 1.0f, 0.60f);
                colSelBg = D2D1::ColorF(0.0f, 0.0f, 0.0f, 0.0f);    colAccent = D2D1::ColorF(0.15f, 0.15f, 0.15f, 0.75f);
            }
        }

        std::wstring fam = d2d.ResolveFontFamily(st.candFont, st.candFallback);
        IDWriteTextFormat* fmtText    = d2d.CreateFormat(fam, st.candWeight, pxSize);
        IDWriteTextFormat* fmtSelText = d2d.CreateFormat(fam, 700   /* 2026-12-15: 選択の字の太さは700に固定（見た目の規定） */, pxSize);
        IDWriteTextFormat* fmtNum     = d2d.CreateFormat(fam, 300, numPxSize);
        if (!fmtText || !fmtSelText || !fmtNum) {
            if (fmtText) fmtText->Release();
            if (fmtSelText) fmtSelText->Release();
            if (fmtNum) fmtNum->Release();
            return;
        }

        std::vector<IDWriteTextLayout*> layouts;
        std::vector<IDWriteTextLayout*> descLayouts;
        layouts.reserve(cands.size());
        descLayouts.reserve(cands.size());
        float maxTextW = 58.0f;
        float maxDescW = 0.0f;
        float maxLineH = pxSize * 1.25f;

        for (int i = 0; i < (int)cands.size(); ++i) {
            const auto& s = cands[i];
            IDWriteTextFormat* useFmt = (i == selIdx) ? fmtSelText : fmtText;
            IDWriteTextLayout* ly = nullptr;
            if (SUCCEEDED(d2d.dwFactory->CreateTextLayout(s.c_str(), (UINT32)s.size(), useFmt, 640.0f, 80.0f, &ly))) {
                DWRITE_TEXT_METRICS tm = {};
                ly->GetMetrics(&tm);
                maxTextW = std::max(maxTextW, tm.widthIncludingTrailingWhitespace);
                maxLineH = std::max(maxLineH, tm.height);
                layouts.push_back(ly);

                IDWriteTextLayout* dly = nullptr;
                if (i < (int)descs.size() && !descs[i].empty()) {
                    if (SUCCEEDED(d2d.dwFactory->CreateTextLayout(descs[i].c_str(), (UINT32)descs[i].size(), fmtNum, 240.0f, 60.0f, &dly)) && dly) {
                        DWRITE_TEXT_METRICS dtm = {};
                        dly->GetMetrics(&dtm);
                        maxDescW = std::max(maxDescW, dtm.widthIncludingTrailingWhitespace);
                    }
                }
                descLayouts.push_back(dly);
            }
        }
        if (layouts.empty()) {
            fmtText->Release();
            fmtSelText->Release();
            fmtNum->Release();
            return;
        }

        int padX = std::max(8, st.candPadX);
        int padY = std::max(3, st.candRowPadY);
        showNums = false;   // v11: 番号とページ数は出さない（数字キーでの選択は、表示なしで効く）。ページは、上端のメーター（R-120）で示す
        float numColW = showNums ? (numPxSize * 1.45f) : 0.0f;
        float descGap = (maxDescW > 0.0f) ? 14.0f : 0.0f;
        m_rowHeight = (int)std::ceil(maxLineH + padY * 2.0f);
        m_topPad = 4;
        m_rowCount = (int)layouts.size();

        bool showPageBadge = (showNums && pageTotal > 1);
        int badgeH = showPageBadge ? (int)std::ceil(numPxSize * 1.35f) : 0;

        int w = (int)std::ceil(padX * 2 + numColW + maxTextW + descGap + maxDescW + 12.0f);
        w = std::max(76, std::min(640, w));
        int h = m_topPad * 2 + m_rowHeight * m_rowCount + badgeH;

        // R-120: 上端のメーター（縦長の細い棒をページ数だけ並べ、今のページだけ明るくする）。寸法は、拡大のあとで一度だけ整数に丸め、全棒に同じ値を使う
        float scM = dpi / 96.0f;
        bool meterOn = st.meterEnabled && pageTotal > 1;
        int mBw = 0, mBh = 0, mGap = 0, mPitch = 0, mBlockH = 0, mX0 = padX;
        if (meterOn) {
            mBw = std::max(1, (int)std::lround(st.meterW * scM));
            mBh = std::max(2, (int)std::lround(st.meterH * scM));
            mGap = std::max(1, (int)std::lround(st.meterGap * scM));
            mPitch = mBw + mGap;
            int inner = w - 2 * padX;
            if (pageTotal * mPitch - mGap > inner) {   // 窓に収まらないときだけ、全棒を同じ整数のピッチに縮める
                mPitch = std::max(2, (inner + mGap) / pageTotal);
                mBw = std::max(1, mPitch - mGap);
            }
            mBlockH = 1 + mBh + std::max(2, (int)std::lround(3 * scM));
        }
        m_meterOff = mBlockH;
        h += mBlockH;

        BITMAPINFO bmi = {};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = w;
        bmi.bmiHeader.biHeight = -h;
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        bmi.bmiHeader.biCompression = BI_RGB;

        void* bits = nullptr;
        HDC scrDC = GetDC(nullptr);
        HDC memDC = CreateCompatibleDC(scrDC);
        HBITMAP hbm = CreateDIBSection(scrDC, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
        if (hbm && memDC) {
            HGDIOBJ oldBm = SelectObject(memDC, hbm);
            std::memset(bits, 0, (size_t)w * (size_t)h * 4);

            RECT rcBind = { 0, 0, w, h };
            if (SUCCEEDED(d2d.dcRT->BindDC(memDC, &rcBind))) {
                d2d.dcRT->BeginDraw();
                d2d.dcRT->Clear(D2D1::ColorF(0, 0, 0, 0));

                ID2D1SolidColorBrush* brBg     = nullptr;
                ID2D1SolidColorBrush* brSelBg  = nullptr;
                ID2D1SolidColorBrush* brBorder = nullptr;
                ID2D1SolidColorBrush* brAccent = nullptr;
                ID2D1SolidColorBrush* brText   = nullptr;
                ID2D1SolidColorBrush* brSelTxt = nullptr;
                ID2D1SolidColorBrush* brNum    = nullptr;

                d2d.dcRT->CreateSolidColorBrush(colBg, &brBg);
                d2d.dcRT->CreateSolidColorBrush(colSelBg, &brSelBg);
                d2d.dcRT->CreateSolidColorBrush(st.candBorder, &brBorder);
                d2d.dcRT->CreateSolidColorBrush(colAccent, &brAccent);
                d2d.dcRT->CreateSolidColorBrush(colText, &brText);
                d2d.dcRT->CreateSolidColorBrush(colSel, &brSelTxt);
                d2d.dcRT->CreateSolidColorBrush(colNum, &brNum);

                D2D1_ROUNDED_RECT rr = D2D1::RoundedRect(
                    D2D1::RectF(0.5f, 0.5f, (float)w - 0.5f, (float)h - 0.5f),
                    st.candCornerRad, st.candCornerRad
                );
                if (brBg) d2d.dcRT->FillRoundedRectangle(rr, brBg);

                if (meterOn && d2d.d2dFactory) {
                    int lumM = st.candAutoTheme ? SampleBackdropLuma(rcCaret) : -1;
                    bool dk = (lumM >= 0) ? (lumM < 128) : ((colText.r + colText.g + colText.b) / 3.0f > 0.5f);
                    (void)dk;   // 2026-12-15: 見た目の規定（ベージュの箱）。点灯＝白、消灯＝台より濃い灰（#A6A6A6）、全部の棒に薄い縁（#8C8C8C）
                    D2D1_COLOR_F cOn   = D2D1::ColorF(1.0f, 1.0f, 1.0f, 1.0f);
                    D2D1_COLOR_F cOff  = D2D1::ColorF(0xA6 / 255.0f, 0xA6 / 255.0f, 0xA6 / 255.0f, 1.0f);
                    D2D1_COLOR_F cEdge = D2D1::ColorF(0x8C / 255.0f, 0x8C / 255.0f, 0x8C / 255.0f, 1.0f);
                    ID2D1SolidColorBrush* brEdge = nullptr;
                    d2d.dcRT->CreateSolidColorBrush(cEdge, &brEdge);
                    ID2D1SolidColorBrush* brOn = nullptr; ID2D1SolidColorBrush* brOff = nullptr;
                    d2d.dcRT->CreateSolidColorBrush(cOn, &brOn);
                    d2d.dcRT->CreateSolidColorBrush(cOff, &brOff);
                    float rx = mBw / 2.0f;
                    float ryT = std::min(rx * st.meterRatio, (float)mBh - 1.0f);
                    int cur0 = std::max(0, std::min(pageTotal - 1, pageCur - 1));
                    for (int pi = 0; pi < pageTotal; ++pi) {
                        float x = (float)(mX0 + pi * mPitch);
                        if (x + mBw > (float)w - 1.0f) break;
                        float y0 = 1.0f, yb = 1.0f + (float)mBh;
                        ID2D1PathGeometry* geo = nullptr;
                        if (SUCCEEDED(d2d.d2dFactory->CreatePathGeometry(&geo)) && geo) {
                            ID2D1GeometrySink* sink = nullptr;
                            if (SUCCEEDED(geo->Open(&sink)) && sink) {
                                sink->BeginFigure(D2D1::Point2F(x, y0), D2D1_FIGURE_BEGIN_FILLED);
                                sink->AddLine(D2D1::Point2F(x + mBw, y0));
                                sink->AddLine(D2D1::Point2F(x + mBw, yb - ryT));
                                sink->AddArc(D2D1::ArcSegment(D2D1::Point2F(x, yb - ryT), D2D1::SizeF(rx, ryT), 0.0f,
                                                             D2D1_SWEEP_DIRECTION_CLOCKWISE, D2D1_ARC_SIZE_SMALL));
                                sink->EndFigure(D2D1_FIGURE_END_CLOSED);
                                sink->Close();
                                sink->Release();
                                ID2D1SolidColorBrush* bb = (pi == cur0) ? brOn : brOff;
                                if (bb) d2d.dcRT->FillGeometry(geo, bb);
                                if (brEdge) d2d.dcRT->DrawGeometry(geo, brEdge, 1.0f);
                            }
                            geo->Release();
                        }
                    }
                    if (brOn) brOn->Release();
                    if (brOff) brOff->Release();
                    if (brEdge) brEdge->Release();
                }

                for (int i = 0; i < m_rowCount; ++i) {
                    float ry = (float)(m_topPad + m_meterOff + i * m_rowHeight);
                    bool isSel = (i == selIdx);
                    if (isSel && brSelBg) {
                        d2d.dcRT->FillRectangle(D2D1::RectF(1.0f, ry, (float)w - 1.0f, ry + m_rowHeight), brSelBg);
                    }
                    if (isSel && brAccent) {
                        d2d.dcRT->FillRectangle(D2D1::RectF(1.5f, ry + 2.5f, 5.0f, ry + m_rowHeight - 2.5f), brAccent);
                    }
                    if (showNums && brNum) {
                        wchar_t nb[8];
                        std::swprintf(nb, 8, L"%d", i + 1);
                        IDWriteTextLayout* nly = nullptr;
                        if (SUCCEEDED(d2d.dwFactory->CreateTextLayout(nb, (UINT32)std::wcslen(nb), fmtNum, numColW, (float)m_rowHeight, &nly)) && nly) {
                            DWRITE_TEXT_METRICS ntm = {};
                            nly->GetMetrics(&ntm);
                            float ny = ry + std::max(0.0f, (m_rowHeight - ntm.height) * 0.5f);
                            d2d.dcRT->DrawTextLayout(D2D1::Point2F((float)padX, ny), nly, isSel && brSelTxt ? brSelTxt : brNum);
                            nly->Release();
                        }
                    }
                    DWRITE_TEXT_METRICS tm = {};
                    layouts[i]->GetMetrics(&tm);
                    float ty = ry + std::max(0.0f, (m_rowHeight - tm.height) * 0.5f);
                    ID2D1SolidColorBrush* tb = isSel ? brSelTxt : brText;
                    if (tb) {
                        d2d.dcRT->DrawTextLayout(D2D1::Point2F((float)padX + numColW, ty), layouts[i], tb);
                    }
                    if (descLayouts[i] && brNum) {
                        DWRITE_TEXT_METRICS dtm = {};
                        descLayouts[i]->GetMetrics(&dtm);
                        float dx = std::max((float)padX + numColW + maxTextW + descGap,
                                            (float)(w - padX) - dtm.widthIncludingTrailingWhitespace);
                        float dy = ry + std::max(0.0f, (m_rowHeight - dtm.height) * 0.5f);
                        d2d.dcRT->DrawTextLayout(D2D1::Point2F(dx, dy), descLayouts[i], brNum);
                    }
                }

                if (showPageBadge && brNum) {
                    wchar_t pb[24];
                    std::swprintf(pb, 24, L"%d/%d", pageCur, pageTotal);
                    IDWriteTextLayout* ply = nullptr;
                    if (SUCCEEDED(d2d.dwFactory->CreateTextLayout(pb, (UINT32)std::wcslen(pb), fmtNum, (float)w, (float)badgeH + 4.0f, &ply)) && ply) {
                        DWRITE_TEXT_METRICS ptm = {};
                        ply->GetMetrics(&ptm);
                        float px = std::max((float)padX, (float)(w - padX) - ptm.widthIncludingTrailingWhitespace);
                        float py = (float)(h - badgeH) + std::max(0.0f, (badgeH - ptm.height) * 0.5f) - 1.0f;
                        d2d.dcRT->DrawTextLayout(D2D1::Point2F(px, py), ply, brNum);
                        ply->Release();
                    }
                }

                if (brBorder) d2d.dcRT->DrawRoundedRectangle(rr, brBorder, 1.0f);

                if (brBg) brBg->Release();
                if (brSelBg) brSelBg->Release();
                if (brBorder) brBorder->Release();
                if (brAccent) brAccent->Release();
                if (brText) brText->Release();
                if (brSelTxt) brSelTxt->Release();
                if (brNum) brNum->Release();

                if (d2d.dcRT->EndDraw() == D2DERR_RECREATE_TARGET) d2d.Release();
            }

            int posX = isVertical ? (rcCaret.left - w - 6) : rcCaret.left;
            int posY = isVertical ? rcCaret.top : (rcCaret.top - h - 4);   // v11: 標準は、行の上に出す（文字に干渉しない）
            HMONITOR hMon = MonitorFromPoint({ rcCaret.left, rcCaret.bottom }, MONITOR_DEFAULTTONEAREST);
            MONITORINFO mi = { sizeof(mi) };
            if (GetMonitorInfoW(hMon, &mi)) {
                if (!isVertical && posY < mi.rcWork.top) posY = rcCaret.bottom + 4;   // 上に収まらないときだけ、下へ
                if (isVertical && posX < mi.rcWork.left) posX = rcCaret.right + 6;
                if (posX + w > mi.rcWork.right) posX = std::max((int)mi.rcWork.left, (int)mi.rcWork.right - w - 4);
                if (posX < mi.rcWork.left) posX = mi.rcWork.left;
                if (posY + h > mi.rcWork.bottom) posY = std::max((int)mi.rcWork.top, (int)rcCaret.top - h - 4);
                if (posY < mi.rcWork.top) posY = mi.rcWork.top;
            }
            PresentLayeredBitmap(m_hwnd, posX, posY, w, h, memDC);

            SelectObject(memDC, oldBm);
        }
        if (hbm) DeleteObject(hbm);
        if (memDC) DeleteDC(memDC);
        if (scrDC) ReleaseDC(nullptr, scrDC);
        for (auto* ly : layouts) ly->Release();
        for (auto* dly : descLayouts) { if (dly) dly->Release(); }
        fmtText->Release();
        fmtSelText->Release();
        fmtNum->Release();
    }
};

// ============================================================================
// 7. 非同期ライブ変換タイマーウィンドウ (LiveTimerWindow)
// ============================================================================
class LiveTimerWindow {
public:
    typedef void (*FireCallback)(void* ctx);
    typedef void (*ResultCallback)(void* ctx, WPARAM wp, LPARAM lp);
    static const UINT_PTR TIMER_ID = 7501;
    static const UINT_PTR TIMER_FLUSH = 7502;   // R-123: 保留したキーの再送
    static const UINT_PTR TIMER_IDLE = 7503;    // R-177: 無入力が続いたとき、末尾を変換結果で出す
    FireCallback m_flushCb = nullptr;
    FireCallback m_idleCb = nullptr;
    static const UINT WM_POLL_RESULT = WM_APP + 41;
    ResultCallback m_resCb = nullptr;

    HWND m_hwnd = nullptr;
    FireCallback m_cb = nullptr;
    void* m_ctx = nullptr;

    ~LiveTimerWindow() { Destroy(); }

    static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp) {
        LiveTimerWindow* self = reinterpret_cast<LiveTimerWindow*>(GetWindowLongPtrW(hwnd, GWLP_USERDATA));
        if (msg == WM_TIMER && wp == TIMER_ID && self) {
            KillTimer(hwnd, TIMER_ID);
            if (self->m_cb) self->m_cb(self->m_ctx);
            return 0;
        }
        if (msg == WM_TIMER && wp == TIMER_IDLE && self) {
            KillTimer(hwnd, TIMER_IDLE);
            if (self->m_idleCb) self->m_idleCb(self->m_ctx);
            return 0;
        }
        if (msg == WM_TIMER && wp == TIMER_FLUSH && self) {
            KillTimer(hwnd, TIMER_FLUSH);
            if (self->m_flushCb) self->m_flushCb(self->m_ctx);
            return 0;
        }
        if (msg == WM_POLL_RESULT && self && self->m_resCb) {
            self->m_resCb(self->m_ctx, wp, lp);
            return 0;
        }
        return DefWindowProcW(hwnd, msg, wp, lp);
    }

    bool EnsureCreated() {
        if (m_hwnd && IsWindow(m_hwnd)) return true;
        static const wchar_t* CLS = L"ChaskiV7LiveTimer";
        static bool regged = false;
        if (!regged) {
            WNDCLASSEXW wc = {};
            wc.cbSize = sizeof(wc);
            wc.lpfnWndProc = WndProc;
            wc.hInstance = g_hInst;
            wc.lpszClassName = CLS;
            RegisterClassExW(&wc);
            regged = true;
        }
        m_hwnd = CreateWindowExW(0, CLS, L"", 0, 0, 0, 0, 0, HWND_MESSAGE, nullptr, g_hInst, nullptr);
        if (m_hwnd) SetWindowLongPtrW(m_hwnd, GWLP_USERDATA, reinterpret_cast<LONG_PTR>(this));
        return m_hwnd != nullptr;
    }

    void Schedule(UINT delayMs) {
        if (!EnsureCreated()) return;
        SetTimer(m_hwnd, TIMER_ID, std::max((UINT)15, std::min((UINT)300, delayMs)), nullptr);
    }

    void Cancel() {
        if (m_hwnd && IsWindow(m_hwnd)) { KillTimer(m_hwnd, TIMER_ID); KillTimer(m_hwnd, TIMER_IDLE); }   // R-177: 無入力の予約も、同じ場面で取り消す
    }

    void ScheduleIdle(UINT delayMs) {   // R-177
        if (!EnsureCreated()) return;
        SetTimer(m_hwnd, TIMER_IDLE, std::max((UINT)1, std::min((UINT)5000, delayMs)), nullptr);   // R-179: 下限は呼び出し側（最後の打鍵からの残り）で決める
    }

    void ScheduleFlush(UINT delayMs) {
        if (!EnsureCreated()) return;
        SetTimer(m_hwnd, TIMER_FLUSH, std::max((UINT)50, std::min((UINT)1000, delayMs)), nullptr);
    }

    void CancelFlush() {
        if (m_hwnd && IsWindow(m_hwnd)) KillTimer(m_hwnd, TIMER_FLUSH);
    }

    void Destroy() {
        Cancel();
        CancelFlush();
        if (m_hwnd && IsWindow(m_hwnd)) DestroyWindow(m_hwnd);
        m_hwnd = nullptr;
    }
};

// ============================================================================
// 8. Named Pipe 通信 (\\.\pipe\chaski_v7)
// ============================================================================
struct BrainResp {
    bool valid = false;
    bool stale = false;
    bool eaten = false;
    bool imeOpen = true;
    bool hasPreedit = false;
    bool inNaoshi = false;
    bool hasSakiyomi = false;
    bool canBsRevert = false;
    bool nextWord = false;   // R-98: 次語予測の候補（組み立て中でない状態で出す）
    bool modeChanged = false;
    bool replaceSelection = false;
    int  backDelete = 0;
    int  moveCaret = 0;   // R-132: 組み立て中でないとき、カーソルを動かす字数（負＝左）
    int  caretPos = -1;
    int  conversionMode = 0x0009;
    int  pendingCbMs = 0;
    int  idleCbMs = 0;   // R-177: 無入力がこの時間続いたら、末尾を変換結果で出す
    int  cbGen = 0;
    std::wstring commit;
    std::wstring kochaku;
    std::wstring kasseiPre;
    std::wstring kasseiCur;
    std::wstring kasseiPost;
    std::string  spans;   // v11: 未確定の仮名の部分ごとの種別（<字数><p|l>の並び。p=固定済み、l=未固定）
    std::wstring roma;
    std::wstring kageji;
    std::wstring closerShadow;   // R-131: 影字の閉じ括弧（組み立て中。本物の字ではない）
    bool kagejiIsReplace = false;
    std::wstring kagejiRight;   // R-169: カーソルの右の既存の文字（1行目、最大40字）。板の幅の概算に使う
    bool kagejiOver = false;   // v11: 影字の下に、すでにある文字がある（背景色の板で隠して読めるようにする）
    std::wstring rubyText;
    bool showNums = false;
    std::vector<std::wstring> cands;
    std::vector<std::wstring> candDescs;
    int selIdx = -1;
    int pageCur = 1;
    int candTotal = 0;   // R-122: 脳が持つ候補の総数（窓に出す件数より多いとき、ページ送りができる）
    int pageTotal = 1;
    std::wstring modeBadge = L"あ";
    bool inJunkai = false;
    std::string  junkaiCmd;
    int          junkaiBackOffset = 0;
    int          junkaiOrigLen = 0;
    std::wstring junkaiExpected;
    std::wstring junkaiPrevCommit;
    std::wstring junkaiBadge;
};

static bool WaitOverlappedResult(HANDLE h, OVERLAPPED& ov, DWORD timeoutMs, DWORD* outBytes) {
    DWORD waitRes = WaitForSingleObject(ov.hEvent, timeoutMs);
    if (waitRes == WAIT_OBJECT_0) {
        return GetOverlappedResult(h, &ov, outBytes, FALSE) != FALSE;
    }
    CancelIo(h);
    return false;
}

static BrainResp ParseBrainRespJson(const std::string& raw) {
    BrainResp r;
    if (raw.empty()) return r;
    r.valid            = true;
    r.stale            = JsonGetBool(raw, "stale", false);
    r.eaten            = JsonGetBool(raw, "eaten", false);
    r.imeOpen          = JsonGetBool(raw, "ime_open", true);
    r.hasPreedit       = JsonGetBool(raw, "has_preedit", false);
    r.inNaoshi         = JsonGetBool(raw, "in_naoshi", false);
    r.hasSakiyomi      = JsonGetBool(raw, "has_sakiyomi", false);
    r.canBsRevert      = JsonGetBool(raw, "can_bs_revert", false);
    r.nextWord         = JsonGetBool(raw, "next_word", false);
    r.modeChanged      = JsonGetBool(raw, "mode_changed", false);
    r.replaceSelection = JsonGetBool(raw, "replace_selection", false);
    r.backDelete       = JsonGetInt(raw, "back_delete", 0);
    r.moveCaret        = JsonGetInt(raw, "move_caret", 0);
    r.caretPos         = JsonGetInt(raw, "caret_pos", -1);
    r.conversionMode   = JsonGetInt(raw, "conversion_mode", r.imeOpen ? 0x0009 : 0x0000);
    r.pendingCbMs      = JsonGetInt(raw, "pending_cb_ms", 0);
    r.idleCbMs         = JsonGetInt(raw, "idle_cb_ms", 0);
    r.cbGen            = JsonGetInt(raw, "cb_gen", 0);
    r.commit           = Utf8ToWide(JsonGetStr(raw, "commit"));
    r.kochaku          = Utf8ToWide(JsonGetStr(raw, "kochaku"));
    r.kasseiPre        = Utf8ToWide(JsonGetStr(raw, "kassei_pre"));
    r.kasseiCur        = Utf8ToWide(JsonGetStr(raw, "kassei_cur"));
    r.kasseiPost       = Utf8ToWide(JsonGetStr(raw, "kassei_post"));
    r.spans            = JsonGetStr(raw, "spans");
    r.roma             = Utf8ToWide(JsonGetStr(raw, "roma"));
    r.kageji           = Utf8ToWide(JsonGetStr(raw, "kageji"));
    r.closerShadow     = Utf8ToWide(JsonGetStr(raw, "closer_shadow"));
    r.kagejiIsReplace  = (JsonGetStr(raw, "kageji_kind", "none") == "replace");
    r.kagejiOver       = JsonGetBool(raw, "kageji_over", false);
    r.kagejiRight      = Utf8ToWide(JsonGetStr(raw, "kageji_right"));
    r.rubyText         = Utf8ToWide(JsonGetStr(raw, "ruby_text"));
    r.showNums         = JsonGetBool(raw, "show_nums", false);
    r.cands            = JsonGetWStrArray(raw, "cands");
    r.candDescs        = JsonGetWStrArray(raw, "cand_descs");
    r.selIdx           = JsonGetInt(raw, "sel_idx", -1);
    r.pageCur          = JsonGetInt(raw, "page_cur", 1);
    r.candTotal        = JsonGetInt(raw, "cand_total", 0);
    r.pageTotal        = JsonGetInt(raw, "page_total", 1);
    std::string mb     = JsonGetStr(raw, "mode_badge", "");
    if (!mb.empty()) r.modeBadge = Utf8ToWide(mb);
    else r.modeBadge   = r.imeOpen ? L"あ" : L"A";
    r.inJunkai         = JsonGetBool(raw, "in_junkai", false);
    r.junkaiCmd        = JsonGetStr(raw, "junkai_cmd", "");
    r.junkaiBackOffset = JsonGetInt(raw, "junkai_back_offset", 0);
    r.junkaiOrigLen    = JsonGetInt(raw, "junkai_orig_len", 0);
    r.junkaiExpected   = Utf8ToWide(JsonGetStr(raw, "junkai_expected"));
    r.junkaiPrevCommit = Utf8ToWide(JsonGetStr(raw, "junkai_prev_commit"));
    r.junkaiBadge      = Utf8ToWide(JsonGetStr(raw, "junkai_badge"));
    return r;
}

// v11: パイプの相手（サーバー）が、自分と同じユーザーのプロセスかを確かめる。確かめられないとき（開けない等）は、通す。
static bool PipeServerIsSameUser(HANDLE pipe) {
    ULONG pid = 0;
    if (!GetNamedPipeServerProcessId(pipe, &pid) || pid == 0) return true;
    HANDLE hp = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!hp) return true;
    auto userSid = [](HANDLE tok, std::vector<BYTE>& out) -> bool {
        DWORD n = 0;
        GetTokenInformation(tok, TokenUser, nullptr, 0, &n);
        if (n == 0) return false;
        out.resize(n);
        return GetTokenInformation(tok, TokenUser, out.data(), n, &n) != FALSE;
    };
    bool same = true;
    HANDLE tokS = nullptr, tokM = nullptr;
    if (OpenProcessToken(hp, TOKEN_QUERY, &tokS) && OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &tokM)) {
        std::vector<BYTE> a, b;
        if (userSid(tokS, a) && userSid(tokM, b)) {
            same = EqualSid(((TOKEN_USER*)a.data())->User.Sid, ((TOKEN_USER*)b.data())->User.Sid) != FALSE;
        }
    }
    if (tokS) CloseHandle(tokS);
    if (tokM) CloseHandle(tokM);
    CloseHandle(hp);
    return same;
}

// R-106（2026-12-07）: 脳（トレイの Python）が動いていないとき、DLL が、自分で起動する。
// 以前は HKCU\Software\Hayuma\Launch の文字列を、そのまま実行していた。HKCU は、通常権限のプロセスでも書けるので、
// 昇格したアプリの中の DLL が、書き換えられたコマンドを、昇格した権限で実行する危険があった（セキュリティ点検・高）。
// 今は、レジストリを読まない。コマンドは、次の2つから、DLL 自身が組み立てる（どちらも固定の場所）:
//   実行ファイル = %LOCALAPPDATA%\Microsoft\WindowsApps\pythonw.exe（Store 版 Python の別名。無ければ起動しない）
//   スクリプト   = この DLL と同じフォルダの chaski_tray.pyw（無ければ起動しない）
// 昇格したプロセス（管理者として実行したアプリ）では、起動しない。起動しすぎないよう、1つのプロセスで、30秒に1回まで。
static bool IsProcessElevated() {
    HANDLE tok = nullptr;
    if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &tok)) return true;   // 確かめられないときは、昇格とみなして起動しない
    TOKEN_ELEVATION el = {};
    DWORD n = 0;
    BOOL ok = GetTokenInformation(tok, TokenElevation, &el, sizeof(el), &n);
    CloseHandle(tok);
    return !ok || el.TokenIsElevated != 0;
}

static void LaunchBrainIfNeeded() {
    static ULONGLONG s_last = 0;
    ULONGLONG now = GetTickCount64();
    if (s_last != 0 && now - s_last < 30000) return;
    s_last = now;
    if (IsProcessElevated()) return;
    wchar_t local[MAX_PATH] = {};
    DWORD ln = GetEnvironmentVariableW(L"LOCALAPPDATA", local, MAX_PATH);
    if (ln == 0 || ln >= MAX_PATH) return;
    std::wstring pyw = std::wstring(local) + L"\\Microsoft\\WindowsApps\\pythonw.exe";
    wchar_t mod[MAX_PATH] = {};
    if (!GetModuleFileNameW(g_hInst, mod, MAX_PATH)) return;
    std::wstring dir(mod);
    size_t sl = dir.find_last_of(L"\\/");
    if (sl == std::wstring::npos) return;
    dir.resize(sl);
    std::wstring script = dir + L"\\chaski_tray.pyw";
    if (GetFileAttributesW(pyw.c_str()) == INVALID_FILE_ATTRIBUTES) return;
    if (GetFileAttributesW(script.c_str()) == INVALID_FILE_ATTRIBUTES) return;
    std::wstring cmd = L"\"" + pyw + L"\" \"" + script + L"\"";
    std::vector<wchar_t> buf(cmd.begin(), cmd.end());
    buf.push_back(0);
    STARTUPINFOW si = {};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi = {};
    if (CreateProcessW(nullptr, buf.data(), nullptr, nullptr, FALSE, CREATE_NO_WINDOW | DETACHED_PROCESS, nullptr, dir.c_str(), &si, &pi)) {
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
    }
}

class PersistentPipeClient {
public:
    ~PersistentPipeClient() { Close(); }

    void Close() {
        if (m_hPipe != INVALID_HANDLE_VALUE) {
            CloseHandle(m_hPipe);
            m_hPipe = INVALID_HANDLE_VALUE;
        }
        if (m_hEvent != nullptr) {
            CloseHandle(m_hEvent);
            m_hEvent = nullptr;
        }
    }

    // R-123: 直近の Call が失敗した理由が、パイプ自体が無い（脳が起動していない・準備中）ことだったか
    bool LastFailNoPipe() const { return m_lastNoPipe; }

    BrainResp Call(const std::string& reqJsonIn, DWORD timeoutMs = 260) {
        m_lastNoPipe = false;
        // v11: 要求ごとに通し番号を付ける。再送(2回目の試行)は同じ番号なので、脳が二重に処理しない。
        std::string reqJson = reqJsonIn;
        if (!reqJson.empty() && reqJson.back() == '}') {
            reqJson.pop_back();
            // 通し番号は、プロセス全体で数える（PollWorker の一時的なクライアントや、スレッドごとのクライアントが、
            // それぞれ 1 から数え直すと、同じ seq が何度も届き、脳が古い応答を返し続ける）。起動時刻も混ぜる。
            static std::atomic<ULONGLONG> s_globalSeq{0};
            static const ULONGLONG s_bootTick = GetTickCount64();
            reqJson += ",\"seq\":\"" + std::to_string(GetCurrentProcessId()) + "-" + std::to_string(s_bootTick) + "-" + std::to_string(++s_globalSeq) + "\"}";
        }
        for (int attempt = 0; attempt < 2; ++attempt) {
            ULONGLONG deadline = GetTickCount64() + timeoutMs;
            if (!EnsureConnected(deadline)) return BrainResp();
            std::string raw;
            if (Transact(reqJson, deadline, raw)) return ParseBrainRespJson(raw);
            Close();
        }
        return BrainResp();
    }

private:
    bool EnsureConnected(ULONGLONG deadline) {
        if (m_hPipe != INVALID_HANDLE_VALUE && m_hEvent != nullptr) return true;
        Close();
        m_hEvent = CreateEventW(nullptr, TRUE, FALSE, nullptr);
        if (!m_hEvent) return false;
        for (int i = 0; i < 6; ++i) {
            // v11: SECURITY_IDENTIFICATION＝サーバーが、こちらの権限を借りて動くこと（なりすまし）を防ぐ
            HANDLE h = CreateFileW(
                CHASKI_PIPE_NAME, GENERIC_READ | GENERIC_WRITE, 0, nullptr,
                OPEN_EXISTING, FILE_FLAG_OVERLAPPED | SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION, nullptr
            );
            if (h != INVALID_HANDLE_VALUE && !PipeServerIsSameUser(h)) {
                CloseHandle(h);   // 別のユーザーのプロセスが作ったパイプには、入力を送らない
                break;
            }
            if (h != INVALID_HANDLE_VALUE) {
                DWORD mode = PIPE_READMODE_MESSAGE;
                SetNamedPipeHandleState(h, &mode, nullptr, nullptr);
                m_hPipe = h;
                return true;
            }
            if (GetLastError() == ERROR_PIPE_BUSY) {
                ULONGLONG now = GetTickCount64();
                if (now >= deadline) break;
                DWORD rem = (DWORD)std::min((ULONGLONG)50, deadline - now);
                WaitNamedPipeW(CHASKI_PIPE_NAME, std::max((DWORD)10, rem));
            } else {
                if (GetLastError() == ERROR_FILE_NOT_FOUND) { m_lastNoPipe = true; LaunchBrainIfNeeded(); }   // 脳が動いていない
                break;
            }
        }
        Close();
        return false;
    }

    bool Transact(const std::string& reqJson, ULONGLONG deadline, std::string& outRaw) {
        outRaw.clear();
        ResetEvent(m_hEvent);
        OVERLAPPED ovW = {};
        ovW.hEvent = m_hEvent;
        DWORD written = 0;
        BOOL wOk = WriteFile(m_hPipe, reqJson.data(), (DWORD)reqJson.size(), &written, &ovW);
        if (!wOk && GetLastError() == ERROR_IO_PENDING) {
            ULONGLONG now = GetTickCount64();
            DWORD rem = (now < deadline) ? (DWORD)(deadline - now) : 1;
            wOk = WaitOverlappedResult(m_hPipe, ovW, rem, &written);
        }
        if (!wOk) return false;

        char buf[16384];
        while (true) {
            ResetEvent(m_hEvent);
            OVERLAPPED ovR = {};
            ovR.hEvent = m_hEvent;
            DWORD nr = 0;
            BOOL rOk = ReadFile(m_hPipe, buf, sizeof(buf), &nr, &ovR);
            DWORD err = rOk ? ERROR_SUCCESS : GetLastError();
            if (!rOk && err == ERROR_IO_PENDING) {
                ULONGLONG now = GetTickCount64();
                if (now >= deadline) { CancelIo(m_hPipe); return false; }
                DWORD rem = (DWORD)(deadline - now);
                if (!WaitOverlappedResult(m_hPipe, ovR, rem, &nr)) return false;
                rOk = TRUE;
                err = ERROR_SUCCESS;
            }
            if (nr > 0) outRaw.append(buf, nr);
            if (rOk) return !outRaw.empty();
            if (err == ERROR_MORE_DATA) continue;
            return false;
        }
    }

    HANDLE m_hPipe  = INVALID_HANDLE_VALUE;
    HANDLE m_hEvent = nullptr;
    ULONGLONG m_seq = 0;
    bool m_lastNoPipe = false;
};

// ============================================================================
// 9. Display Attribute
// ============================================================================
class ChaskiDisplayAttributeInfo : public ITfDisplayAttributeInfo {
public:
    ChaskiDisplayAttributeInfo(const GUID& guid, const wchar_t* desc, const TF_DISPLAYATTRIBUTE& attr)
        : m_ref(1), m_guid(guid), m_desc(desc), m_attr(attr), m_default(attr) { DllAddRef(); }
    ~ChaskiDisplayAttributeInfo() { DllRelease(); }

    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ITfDisplayAttributeInfo)) {
            *ppv = static_cast<ITfDisplayAttributeInfo*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&m_ref);
        if (r == 0) delete this;
        return r;
    }
    STDMETHODIMP GetGUID(GUID* pguid) override { if (!pguid) return E_INVALIDARG; *pguid = m_guid; return S_OK; }
    STDMETHODIMP GetDescription(BSTR* pbstrDesc) override {
        if (!pbstrDesc) return E_INVALIDARG;
        *pbstrDesc = SysAllocString(m_desc.c_str());
        return *pbstrDesc ? S_OK : E_OUTOFMEMORY;
    }
    STDMETHODIMP GetAttributeInfo(TF_DISPLAYATTRIBUTE* pda) override { if (!pda) return E_INVALIDARG; *pda = m_attr; return S_OK; }
    STDMETHODIMP SetAttributeInfo(const TF_DISPLAYATTRIBUTE* pda) override { if (!pda) return E_INVALIDARG; m_attr = *pda; return S_OK; }
    STDMETHODIMP Reset() override { m_attr = m_default; return S_OK; }

private:
    LONG m_ref;
    GUID m_guid;
    std::wstring m_desc;
    TF_DISPLAYATTRIBUTE m_attr;
    TF_DISPLAYATTRIBUTE m_default;
};

static TF_DISPLAYATTRIBUTE MakeUnderlineAttr(TF_DA_LINESTYLE ls, BOOL bold, COLORREF lineColor, bool useColor) {
    TF_DISPLAYATTRIBUTE da = {};
    da.crText.type = TF_CT_NONE;
    da.crBk.type   = TF_CT_NONE;
    da.lsStyle     = ls;
    da.fBoldLine   = bold;
    if (useColor) { da.crLine.type = TF_CT_COLORREF; da.crLine.cr = lineColor; }
    else { da.crLine.type = TF_CT_NONE; }
    da.bAttr = TF_ATTR_INPUT;
    return da;
}

static TF_DISPLAYATTRIBUTE MakeFocusBgAttr() {
    TF_DISPLAYATTRIBUTE da = {};
    da.crText.type = TF_CT_COLORREF;
    da.crText.cr   = RGB(20, 26, 36);
    da.crBk.type   = TF_CT_COLORREF;
    da.crBk.cr     = RGB(222, 233, 246);
    da.lsStyle     = TF_LS_SOLID;
    da.fBoldLine   = TRUE;
    da.crLine.type = TF_CT_COLORREF;
    da.crLine.cr   = RGB(42, 92, 148);
    da.bAttr       = TF_ATTR_TARGET_CONVERTED;
    return da;
}

class ChaskiEnumDisplayAttr : public IEnumTfDisplayAttributeInfo {
public:
    ChaskiEnumDisplayAttr(ULONG idx = 0) : m_ref(1), m_idx(idx) { DllAddRef(); }
    ~ChaskiEnumDisplayAttr() { DllRelease(); }

    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IEnumTfDisplayAttributeInfo)) {
            *ppv = static_cast<IEnumTfDisplayAttributeInfo*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&m_ref);
        if (r == 0) delete this;
        return r;
    }
    STDMETHODIMP Clone(IEnumTfDisplayAttributeInfo** ppEnum) override {
        if (!ppEnum) return E_INVALIDARG;
        *ppEnum = new ChaskiEnumDisplayAttr(m_idx);
        return S_OK;
    }
    STDMETHODIMP Next(ULONG ulCount, ITfDisplayAttributeInfo** rgInfo, ULONG* pcFetched) override {
        if (!rgInfo) return E_INVALIDARG;
        ULONG fetched = 0;
        while (fetched < ulCount && m_idx < 4) rgInfo[fetched++] = CreateByIndex(m_idx++);
        if (pcFetched) *pcFetched = fetched;
        return (fetched == ulCount) ? S_OK : S_FALSE;
    }
    STDMETHODIMP Reset() override { m_idx = 0; return S_OK; }
    STDMETHODIMP Skip(ULONG ulCount) override {
        if (m_idx + ulCount > 4) { m_idx = 4; return S_FALSE; }
        m_idx += ulCount;
        return S_OK;
    }
    static ITfDisplayAttributeInfo* CreateByIndex(ULONG i) {
        switch (i) {
            case 0: return new ChaskiDisplayAttributeInfo(GUID_ChaskiV7AttrKochaku, L"Chaski Kochaku",
                        MakeUnderlineAttr(TF_LS_SOLID, FALSE, RGB(122, 122, 122), true));
            case 1: return new ChaskiDisplayAttributeInfo(GUID_ChaskiV7AttrKassei, L"Chaski Kassei",
                        MakeUnderlineAttr(TF_LS_DOT, FALSE, 0, false));
            case 2: return new ChaskiDisplayAttributeInfo(GUID_ChaskiV7AttrFocus, L"Chaski Focus",
                        MakeFocusBgAttr());
            default: return new ChaskiDisplayAttributeInfo(GUID_ChaskiV7AttrRoma, L"Chaski Roma",
                        MakeUnderlineAttr(TF_LS_SQUIGGLE, FALSE, 0, false));
        }
    }
private:
    LONG m_ref;
    ULONG m_idx;
};

// ============================================================================
// 10. LangBar & 周囲・選択テキスト読み取りセッション
// ============================================================================
class ChaskiV7TextService;

class ChaskiLangBarButton : public ITfLangBarItemButton, public ITfSource {
public:
    ChaskiLangBarButton(ChaskiV7TextService* svc) : m_ref(1), m_svc(svc), m_sink(nullptr) {
        DllAddRef();
        m_info.clsidService = CLSID_ChaskiV7TextService;
        m_info.guidItem = GUID_LBI_INPUTMODE;   // 普通の IME と同じ「入力モードの表示」の識別子（Windows 10/11 のタスクバーの あ／A が、これを見る）
        m_info.dwStyle = TF_LBI_STYLE_BTN_BUTTON | TF_LBI_STYLE_SHOWNINTRAY;
        m_info.ulSort = 0;
        std::wcsncpy(m_info.szDescription, L"はゆま入力モード", TF_LBI_DESC_MAXLEN - 1);
    }
    ~ChaskiLangBarButton() {
        if (m_sink) m_sink->Release();
        DllRelease();
    }

    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ITfLangBarItem) || IsEqualIID(riid, IID_ITfLangBarItemButton)) {
            *ppv = static_cast<ITfLangBarItemButton*>(this);
        } else if (IsEqualIID(riid, IID_ITfSource)) {
            *ppv = static_cast<ITfSource*>(this);
        } else {
            return E_NOINTERFACE;
        }
        AddRef();
        return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&m_ref);
        if (r == 0) delete this;
        return r;
    }
    STDMETHODIMP GetInfo(TF_LANGBARITEMINFO* pInfo) override { if (!pInfo) return E_INVALIDARG; *pInfo = m_info; return S_OK; }
    STDMETHODIMP GetStatus(DWORD* pdwStatus) override { if (!pdwStatus) return E_INVALIDARG; *pdwStatus = 0; return S_OK; }
    STDMETHODIMP Show(BOOL) override { return S_OK; }
    STDMETHODIMP GetTooltipString(BSTR* pbstrToolTip) override {
        if (!pbstrToolTip) return E_INVALIDARG;
        std::wstring tip = L"はゆま v11 (" + m_badge + L")";
        *pbstrToolTip = SysAllocString(tip.c_str());
        return S_OK;
    }
    STDMETHODIMP OnClick(TfLBIClick click, POINT, const RECT*) override;
    STDMETHODIMP InitMenu(ITfMenu*) override { return E_NOTIMPL; }
    STDMETHODIMP OnMenuSelect(UINT) override { return E_NOTIMPL; }
    STDMETHODIMP GetIcon(HICON* phIcon) override {
        if (!phIcon) return E_INVALIDARG;
        *phIcon = CreateModeIcon(m_badge.c_str());
        return *phIcon ? S_OK : E_FAIL;
    }
    STDMETHODIMP GetText(BSTR* pbstrText) override {
        if (!pbstrText) return E_INVALIDARG;
        *pbstrText = SysAllocString(m_badge.c_str());
        return S_OK;
    }
    STDMETHODIMP AdviseSink(REFIID riid, IUnknown* punk, DWORD* pdwCookie) override {
        if (!IsEqualIID(riid, IID_ITfLangBarItemSink) || !punk || !pdwCookie) return E_INVALIDARG;
        if (m_sink) return CONNECT_E_ADVISELIMIT;
        if (FAILED(punk->QueryInterface(IID_ITfLangBarItemSink, (void**)&m_sink))) return E_NOINTERFACE;
        *pdwCookie = 1;
        return S_OK;
    }
    STDMETHODIMP UnadviseSink(DWORD dwCookie) override {
        if (dwCookie != 1 || !m_sink) return CONNECT_E_NOCONNECTION;
        m_sink->Release();
        m_sink = nullptr;
        return S_OK;
    }
    void SetModeState(bool open, const std::wstring& badge) {
        std::wstring nb = badge.empty() ? (open ? L"あ" : L"A") : badge;
        if (m_isOpen == open && m_badge == nb) return;
        m_isOpen = open;
        m_badge = nb;
        if (m_sink) m_sink->OnUpdate(TF_LBI_ICON | TF_LBI_TEXT | TF_LBI_TOOLTIP);
    }
    void Detach() { m_svc = nullptr; }

private:
    static HICON CreateModeIcon(const wchar_t* ch) {
        const int sz = 24;
        HDC scr = GetDC(nullptr);
        HDC mem = CreateCompatibleDC(scr);
        BITMAPINFO bmi = {};
        bmi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
        bmi.bmiHeader.biWidth = sz;
        bmi.bmiHeader.biHeight = -sz;
        bmi.bmiHeader.biPlanes = 1;
        bmi.bmiHeader.biBitCount = 32;
        void* bits = nullptr;
        HBITMAP hCol = CreateDIBSection(scr, &bmi, DIB_RGB_COLORS, &bits, nullptr, 0);
        HBITMAP hMsk = CreateBitmap(sz, sz, 1, 1, nullptr);
        HICON hIcon = nullptr;
        if (hCol && hMsk && mem) {
            std::memset(bits, 0, sz * sz * 4);
            HGDIOBJ oldBm = SelectObject(mem, hCol);
            HFONT hf = CreateFontW(-19, 0, 0, 0, FW_REGULAR, FALSE, FALSE, FALSE,
                                   SHIFTJIS_CHARSET, OUT_DEFAULT_PRECIS, CLIP_DEFAULT_PRECIS,
                                   ANTIALIASED_QUALITY, DEFAULT_PITCH, L"M PLUS Rounded 1c");
            HGDIOBJ oldF = SelectObject(mem, hf);
            SetBkMode(mem, TRANSPARENT);
            SetTextColor(mem, RGB(240, 240, 240));
            RECT rc = { 0, 0, sz, sz };
            DrawTextW(mem, ch, -1, &rc, DT_CENTER | DT_VCENTER | DT_SINGLELINE);
            unsigned char* px = (unsigned char*)bits;
            for (int i = 0; i < sz * sz; ++i) {
                unsigned char lum = px[i * 4];
                if (lum > 0) {
                    px[i * 4 + 3] = lum;
                    px[i * 4 + 0] = 255;
                    px[i * 4 + 1] = 255;
                    px[i * 4 + 2] = 255;
                }
            }
            SelectObject(mem, oldF);
            DeleteObject(hf);
            SelectObject(mem, oldBm);
            ICONINFO ii = { TRUE, 0, 0, hMsk, hCol };
            hIcon = CreateIconIndirect(&ii);
        }
        if (hCol) DeleteObject(hCol);
        if (hMsk) DeleteObject(hMsk);
        if (mem) DeleteDC(mem);
        if (scr) ReleaseDC(nullptr, scr);
        return hIcon;
    }

    LONG m_ref;
    ChaskiV7TextService* m_svc;
    ITfLangBarItemSink* m_sink;
    TF_LANGBARITEMINFO m_info = {};
    bool m_isOpen = true;
    std::wstring m_badge = L"あ";
};

class ReadContextEditSession : public ITfEditSession {
public:
    ReadContextEditSession(ITfContext* ctx, ITfComposition* comp, ITfRange* explicitRange,
                           std::wstring* outSel, std::wstring* outL, std::wstring* outR)
        : m_ref(1), m_ctx(ctx), m_comp(comp), m_explicitRange(explicitRange),
          m_outSel(outSel), m_outL(outL), m_outR(outR) {
        if (m_ctx) m_ctx->AddRef();
        if (m_comp) m_comp->AddRef();
        if (m_explicitRange) m_explicitRange->AddRef();
    }
    ~ReadContextEditSession() {
        if (m_explicitRange) m_explicitRange->Release();
        if (m_comp) m_comp->Release();
        if (m_ctx) m_ctx->Release();
    }
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ITfEditSession)) {
            *ppv = static_cast<ITfEditSession*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&m_ref);
        if (r == 0) delete this;
        return r;
    }

    STDMETHODIMP DoEditSession(TfEditCookie ec) override {
        if (!m_ctx) return S_OK;
        ITfRange* anchor = nullptr;
        if (m_explicitRange) {
            anchor = m_explicitRange;
            anchor->AddRef();
        } else if (m_comp) {
            m_comp->GetRange(&anchor);
        }
        if (!anchor) {
            TF_SELECTION sel = {};
            ULONG fetched = 0;
            if (SUCCEEDED(m_ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched == 1 && sel.range) {
                anchor = sel.range;
            }
        }
        if (!anchor) return S_OK;

        if (m_outSel) {
            BOOL isEmpty = TRUE;
            if (SUCCEEDED(anchor->IsEmpty(ec, &isEmpty)) && !isEmpty) {
                wchar_t buf[40] = {};
                ULONG got = 0;
                if (SUCCEEDED(anchor->GetText(ec, 0, buf, 34, &got)) && got > 0 && got <= 32) {
                    std::wstring s(buf, got);
                    if (s.find_first_of(L"\r\n") == std::wstring::npos) {
                        *m_outSel = s;
                    }
                }
            }
        }

        if (m_outL) {
            ITfRange* lr = nullptr;
            if (SUCCEEDED(anchor->Clone(&lr)) && lr) {
                lr->Collapse(ec, TF_ANCHOR_START);
                LONG shifted = 0;
                lr->ShiftStart(ec, -40, &shifted, nullptr);
                wchar_t buf[48] = {};
                ULONG got = 0;
                if (SUCCEEDED(lr->GetText(ec, 0, buf, 44, &got)) && got > 0) {
                    std::wstring s(buf, got);
                    size_t nl = s.find_last_of(L"\r\n");
                    if (nl != std::wstring::npos) s = s.substr(nl + 1);
                    *m_outL = s;
                }
                lr->Release();
            }
        }

        if (m_outR) {
            ITfRange* rr = nullptr;
            if (SUCCEEDED(anchor->Clone(&rr)) && rr) {
                rr->Collapse(ec, TF_ANCHOR_END);
                LONG shifted = 0;
                rr->ShiftEnd(ec, 30, &shifted, nullptr);
                wchar_t buf[36] = {};
                ULONG got = 0;
                if (SUCCEEDED(rr->GetText(ec, 0, buf, 32, &got)) && got > 0) {
                    std::wstring s(buf, got);
                    size_t nl = s.find_first_of(L"\r\n");
                    if (nl != std::wstring::npos) s.resize(nl);
                    *m_outR = s;
                }
                rr->Release();
            }
        }

        anchor->Release();
        return S_OK;
    }

private:
    LONG m_ref;
    ITfContext* m_ctx;
    ITfComposition* m_comp;
    ITfRange* m_explicitRange;
    std::wstring* m_outSel;
    std::wstring* m_outL;
    std::wstring* m_outR;
};

// ============================================================================
// 11. メイン TSF テキストサービス (ChaskiV7TextService)
//     + ITfTextEditSink + ITfFunctionProvider + ITfFnReconversion
// ============================================================================
class ChaskiV7TextService
    : public ITfTextInputProcessorEx
    , public ITfThreadMgrEventSink
    , public ITfTextEditSink
    , public ITfTextLayoutSink
    , public ITfCompartmentEventSink
    , public ITfKeyEventSink
    , public ITfCompositionSink
    , public ITfDisplayAttributeProvider
    , public ITfFunctionProvider
    , public ITfFnReconversion
{
public:
    ChaskiV7TextService() : m_ref(1) {
        DllAddRef();
        m_candWin.m_pickCb = &OnCandPickedStatic;
        m_candWin.m_ctxMenuCb = &OnCandCtxMenuStatic;
        m_candWin.m_wheelCb = &OnCandWheelStatic;
        m_candWin.m_pickCtx = this;
        m_liveTimer.m_cb = &OnLiveTimerStatic;
        m_liveTimer.m_resCb = &OnLivePollResultStatic;
        m_liveTimer.m_flushCb = &OnHeldFlushStatic;
        m_liveTimer.m_idleCb = &OnTailIdleStatic;
        m_liveTimer.m_ctx = this;
    }
    ~ChaskiV7TextService() {
        m_liveTimer.Destroy();
        m_ghost.Destroy();
        m_ruby.Destroy();
        m_candWin.Destroy();
        DllRelease();
    }

    // IUnknown
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ITfTextInputProcessor) || IsEqualIID(riid, IID_ITfTextInputProcessorEx)) {
            *ppv = static_cast<ITfTextInputProcessorEx*>(this);
        } else if (IsEqualIID(riid, IID_ITfThreadMgrEventSink)) {
            *ppv = static_cast<ITfThreadMgrEventSink*>(this);
        } else if (IsEqualIID(riid, IID_ITfTextEditSink)) {
            *ppv = static_cast<ITfTextEditSink*>(this);
        } else if (IsEqualIID(riid, IID_ITfTextLayoutSink)) {
            *ppv = static_cast<ITfTextLayoutSink*>(this);
        } else if (IsEqualIID(riid, IID_ITfCompartmentEventSink)) {
            *ppv = static_cast<ITfCompartmentEventSink*>(this);
        } else if (IsEqualIID(riid, IID_ITfKeyEventSink)) {
            *ppv = static_cast<ITfKeyEventSink*>(this);
        } else if (IsEqualIID(riid, IID_ITfCompositionSink)) {
            *ppv = static_cast<ITfCompositionSink*>(this);
        } else if (IsEqualIID(riid, IID_ITfDisplayAttributeProvider)) {
            *ppv = static_cast<ITfDisplayAttributeProvider*>(this);
        } else if (IsEqualIID(riid, IID_ITfFunctionProvider)) {
            *ppv = static_cast<ITfFunctionProvider*>(this);
        } else if (IsEqualIID(riid, IID_ITfFnReconversion) || IsEqualIID(riid, IID_ITfFunction)) {
            *ppv = static_cast<ITfFnReconversion*>(this);
        } else {
            return E_NOINTERFACE;
        }
        AddRef();
        return S_OK;
    }
    STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
    STDMETHODIMP_(ULONG) Release() override {
        LONG r = InterlockedDecrement(&m_ref);
        if (r == 0) delete this;
        return r;
    }

    // ITfFunctionProvider & ITfFnReconversion (Word/メモ帳/ブラウザ右クリック「再変換」対応)
    STDMETHODIMP GetType(GUID* pguid) override {
        if (!pguid) return E_INVALIDARG;
        *pguid = CLSID_ChaskiV7TextService;
        return S_OK;
    }
    STDMETHODIMP GetDescription(BSTR* pbstrDesc) override {
        if (!pbstrDesc) return E_INVALIDARG;
        *pbstrDesc = SysAllocString(L"はゆま再変換");
        return *pbstrDesc ? S_OK : E_OUTOFMEMORY;
    }
    STDMETHODIMP GetFunction(REFGUID rguid, REFIID riid, IUnknown** ppunk) override {
        if (!ppunk) return E_INVALIDARG;
        *ppunk = nullptr;
        if (IsEqualGUID(rguid, GUID_NULL) && IsEqualIID(riid, IID_ITfFnReconversion)) {
            *ppunk = static_cast<ITfFnReconversion*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }
    STDMETHODIMP GetDisplayName(BSTR* pbstrName) override {
        if (!pbstrName) return E_INVALIDARG;
        *pbstrName = SysAllocString(L"はゆま再変換");
        return *pbstrName ? S_OK : E_OUTOFMEMORY;
    }
    STDMETHODIMP QueryRange(ITfRange* pRange, ITfRange** ppNewRange, BOOL* pfConvertable) override {
        if (pfConvertable) *pfConvertable = FALSE;
        if (ppNewRange) *ppNewRange = nullptr;
        if (!pRange) return E_INVALIDARG;
        if (ppNewRange) pRange->Clone(ppNewRange);
        if (pfConvertable) *pfConvertable = TRUE;
        return S_OK;
    }
    STDMETHODIMP GetReconversion(ITfRange*, ITfCandidateList**) override {
        return E_NOTIMPL;
    }
    STDMETHODIMP Reconvert(ITfRange* pRange) override {
        if (!pRange) return E_INVALIDARG;
        ITfContext* ctx = nullptr;
        if (FAILED(pRange->GetContext(&ctx)) || !ctx) return E_FAIL;
        std::wstring selTxt, surL, surR;
        QueryContextText(ctx, pRange, &selTxt, &surL, &surR);
        if (selTxt.empty()) { ctx->Release(); return S_FALSE; }
        std::string req = "{\"op\":\"reconvert_selection\",\"text\":\"" + JsonEscape(WideToUtf8(selTxt)) +
                          "\",\"sur_left\":\"" + JsonEscape(WideToUtf8(surL)) +
                          "\",\"sur_right\":\"" + JsonEscape(WideToUtf8(surR)) + "\"}";
        BrainResp resp = CallPipeCtx(ctx, req);
        if (resp.valid && resp.replaceSelection) {
            ApplyBrainResponse(ctx, resp, pRange);
            ctx->Release();
            return S_OK;
        }
        ctx->Release();
        return S_FALSE;
    }

    // ITfTextInputProcessor / Ex
    STDMETHODIMP Activate(ITfThreadMgr* ptim, TfClientId tid) override {
        return ActivateEx(ptim, tid, 0);
    }
    STDMETHODIMP ActivateEx(ITfThreadMgr* ptim, TfClientId tid, DWORD) override {
        m_threadMgr = ptim;
        if (m_threadMgr) m_threadMgr->AddRef();
        m_clientId = tid;
        {   // 動いている版の確認: この DLL のビルド日時を、脳の診断ログ（[VER]）に残す
            char vb[200];
            std::snprintf(vb, sizeof(vb), "{\"op\":\"dll_ver\",\"build\":\"%s %s\",\"pid\":%lu}", __DATE__, __TIME__, (unsigned long)GetCurrentProcessId());
            m_pipe.Call(vb, 40);
        }

        ITfCategoryMgr* catMgr = nullptr;
        if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER, IID_ITfCategoryMgr, (void**)&catMgr))) {
            catMgr->RegisterGUID(GUID_ChaskiV7AttrKochaku, &m_atomKochaku);
            catMgr->RegisterGUID(GUID_ChaskiV7AttrKassei,  &m_atomKassei);
            catMgr->RegisterGUID(GUID_ChaskiV7AttrFocus,   &m_atomFocus);
            catMgr->RegisterGUID(GUID_ChaskiV7AttrRoma,    &m_atomRoma);
            catMgr->Release();
        }

        ITfSource* src = nullptr;
        if (m_threadMgr && SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfSource, (void**)&src))) {
            src->AdviseSink(IID_ITfThreadMgrEventSink, static_cast<ITfThreadMgrEventSink*>(this), &m_tmSinkCookie);
            src->Release();
        }

        ITfKeystrokeMgr* ksm = nullptr;
        if (m_threadMgr && SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfKeystrokeMgr, (void**)&ksm))) {
            ksm->AdviseKeyEventSink(m_clientId, static_cast<ITfKeyEventSink*>(this), TRUE);
            ksm->Release();
        }

        ITfSourceSingle* srcSingle = nullptr;
        if (m_threadMgr && SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfSourceSingle, (void**)&srcSingle))) {
            srcSingle->AdviseSingleSink(m_clientId, IID_ITfFunctionProvider, static_cast<ITfFunctionProvider*>(this));
            srcSingle->Release();
        }

        ITfLangBarItemMgr* lbim = nullptr;
        if (m_threadMgr && SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfLangBarItemMgr, (void**)&lbim))) {
            m_langBarBtn = new ChaskiLangBarButton(this);
            lbim->AddItem(m_langBarBtn);
            lbim->Release();
        }

        // ★外部アプリからの IME ON/OFF 要求 (Vim Esc英数化・Excelセル・半角欄等) を受信
        if (m_threadMgr) {
            ITfCompartmentMgr* cm = nullptr;
            if (SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfCompartmentMgr, (void**)&cm)) && cm) {
                if (SUCCEEDED(cm->GetCompartment(GUID_COMPARTMENT_KEYBOARD_OPENCLOSE, &m_openCloseComp)) && m_openCloseComp) {
                    ITfSource* csrc = nullptr;
                    if (SUCCEEDED(m_openCloseComp->QueryInterface(IID_ITfSource, (void**)&csrc)) && csrc) {
                        csrc->AdviseSink(IID_ITfCompartmentEventSink, static_cast<ITfCompartmentEventSink*>(this), &m_openCloseSinkCookie);
                        csrc->Release();
                    }
                }
                if (SUCCEEDED(cm->GetCompartment(GUID_COMPARTMENT_KEYBOARD_INPUTMODE_CONVERSION, &m_convModeComp)) && m_convModeComp) {
                    ITfSource* csrc2 = nullptr;
                    if (SUCCEEDED(m_convModeComp->QueryInterface(IID_ITfSource, (void**)&csrc2)) && csrc2) {
                        csrc2->AdviseSink(IID_ITfCompartmentEventSink, static_cast<ITfCompartmentEventSink*>(this), &m_convModeSinkCookie);
                        csrc2->Release();
                    }
                }
                cm->Release();
            }
        }

        if (m_threadMgr) {
            ITfDocumentMgr* dm = nullptr;
            if (SUCCEEDED(m_threadMgr->GetFocus(&dm)) && dm) {
                ITfContext* topCtx = nullptr;
                if (SUCCEEDED(dm->GetTop(&topCtx)) && topCtx) {
                    AttachFocusContext(topCtx);
                    topCtx->Release();
                }
                dm->Release();
            }
        }

        m_style.ReloadIfChanged();
        m_keymap.ReloadIfChanged();
        BrainResp st = CallPipeCtx(m_focusCtx, "{\"op\":\"get_status\"}");
        if (st.valid) {
            m_imeOpen = st.imeOpen;
            m_modeBadge = st.modeBadge;
        }
        SyncOpenCloseCompartment();
        return S_OK;
    }

    STDMETHODIMP Deactivate() override {
        m_liveTimer.Cancel();
        CommitAndEndComposition(m_focusCtx, /*allowSync=*/true);
        HideOverlays();
        DetachFocusContext();
        ResetLocalFlags();

        if (m_openCloseComp) {
            if (m_openCloseSinkCookie != TF_INVALID_COOKIE) {
                ITfSource* csrc = nullptr;
                if (SUCCEEDED(m_openCloseComp->QueryInterface(IID_ITfSource, (void**)&csrc)) && csrc) {
                    csrc->UnadviseSink(m_openCloseSinkCookie);
                    csrc->Release();
                }
                m_openCloseSinkCookie = TF_INVALID_COOKIE;
            }
            m_openCloseComp->Release();
            m_openCloseComp = nullptr;
        }
        if (m_convModeComp) {
            if (m_convModeSinkCookie != TF_INVALID_COOKIE) {
                ITfSource* csrc2 = nullptr;
                if (SUCCEEDED(m_convModeComp->QueryInterface(IID_ITfSource, (void**)&csrc2)) && csrc2) {
                    csrc2->UnadviseSink(m_convModeSinkCookie);
                    csrc2->Release();
                }
                m_convModeSinkCookie = TF_INVALID_COOKIE;
            }
            m_convModeComp->Release();
            m_convModeComp = nullptr;
        }
        m_pipe.Close();

        if (m_threadMgr) {
            ITfSourceSingle* srcSingle = nullptr;
            if (SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfSourceSingle, (void**)&srcSingle))) {
                srcSingle->UnadviseSingleSink(m_clientId, IID_ITfFunctionProvider);
                srcSingle->Release();
            }
            ITfLangBarItemMgr* lbim = nullptr;
            if (m_langBarBtn && SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfLangBarItemMgr, (void**)&lbim))) {
                lbim->RemoveItem(m_langBarBtn);
                lbim->Release();
            }
            if (m_langBarBtn) { m_langBarBtn->Detach(); m_langBarBtn->Release(); m_langBarBtn = nullptr; }

            ITfKeystrokeMgr* ksm = nullptr;
            if (SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfKeystrokeMgr, (void**)&ksm))) {
                ksm->UnadviseKeyEventSink(m_clientId);
                ksm->Release();
            }
            ITfSource* src = nullptr;
            if (m_tmSinkCookie != TF_INVALID_COOKIE && SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfSource, (void**)&src))) {
                src->UnadviseSink(m_tmSinkCookie);
                src->Release();
            }
            m_tmSinkCookie = TF_INVALID_COOKIE;
            m_threadMgr->Release();
            m_threadMgr = nullptr;
        }
        m_d2d.Release();
        return S_OK;
    }

    // ITfThreadMgrEventSink
    STDMETHODIMP OnInitDocumentMgr(ITfDocumentMgr*) override { return S_OK; }
    STDMETHODIMP OnUninitDocumentMgr(ITfDocumentMgr*) override { return S_OK; }
    STDMETHODIMP OnSetFocus(ITfDocumentMgr* pdimFocus, ITfDocumentMgr*) override {
        ITfContext* nextCtx = nullptr;
        if (pdimFocus) pdimFocus->GetTop(&nextCtx);
        if (nextCtx == m_focusCtx) {
            if (nextCtx) nextCtx->Release();
            return S_OK;
        }
        m_liveTimer.Cancel();
        CommitAndEndComposition(m_focusCtx, /*allowSync=*/true);
        HideOverlays();
        DetachFocusContext();
        ResetLocalFlags();
        if (nextCtx) {
            AttachFocusContext(nextCtx);
            nextCtx->Release();
        }
        BrainResp fc = CallPipeCtx(m_focusCtx, "{\"op\":\"focus_ctx\"}");
        if (fc.valid) {
            m_imeOpen = fc.imeOpen;
            m_modeBadge = fc.modeBadge;
            SyncOpenCloseCompartment();
        }
        return S_OK;
    }
    STDMETHODIMP OnPushContext(ITfContext* pic) override {
        if (pic && pic != m_focusCtx) {
            m_liveTimer.Cancel();
            CommitAndEndComposition(m_focusCtx, /*allowSync=*/true);
            HideOverlays();
            DetachFocusContext();
            ResetLocalFlags();
            AttachFocusContext(pic);
            CallPipeCtx(m_focusCtx, "{\"op\":\"danmyaku\",\"reason\":\"push_context\"}");
        }
        return S_OK;
    }
    STDMETHODIMP OnPopContext(ITfContext* pic) override {
        if (pic && pic == m_focusCtx) {
            m_liveTimer.Cancel();
            CommitAndEndComposition(m_focusCtx, /*allowSync=*/true);
            HideOverlays();
            DetachFocusContext();
            ResetLocalFlags();
            CallPipeCtx(m_focusCtx, "{\"op\":\"danmyaku\",\"reason\":\"pop_context\"}");
        }
        return S_OK;
    }

    // ITfTextEditSink (v9.2 三重防御: 自前 EditSession のロック解放時通知を絶対に外部編集と誤認しない)
    STDMETHODIMP OnEndEdit(ITfContext* pic, TfEditCookie ecReadOnly, ITfEditRecord* pEditRecord) override {
        if (m_inSelfEditDepth > 0 || !pic || !pEditRecord) return S_OK;
        if (pic != m_focusCtx) return S_OK;
        if (m_expectingAsyncEndEdit > 0) {
            --m_expectingAsyncEndEdit;
            return S_OK;
        }

        BOOL selChanged = FALSE;
        pEditRecord->GetSelectionStatus(&selChanged);

        bool textChanged = false;
        IEnumTfRanges* pEnum = nullptr;
        if (SUCCEEDED(pEditRecord->GetTextAndPropertyUpdates(TF_GTP_INCL_TEXT, nullptr, 0, &pEnum)) && pEnum) {
            ITfRange* r = nullptr;
            ULONG got = 0;
            if (SUCCEEDED(pEnum->Next(1, &r, &got)) && got > 0 && r) {
                textChanged = true;
                r->Release();
            }
            pEnum->Release();
        }
        if (!selChanged && !textChanged) return S_OK;

        if (m_composition) {
            bool outsideOrBroken = false;
            int reasonCode = 0;
            ITfRange* compR = nullptr;
            if (SUCCEEDED(m_composition->GetRange(&compR)) && compR) {
                BOOL isEmpty = FALSE;
                if (SUCCEEDED(compR->IsEmpty(ecReadOnly, &isEmpty)) && isEmpty) {
                    outsideOrBroken = true; reasonCode = 1;
                } else {
                    if (textChanged && !m_expectedCompText.empty()) {
                        std::wstring actualText;
                        wchar_t tbuf[1100] = {};
                        ULONG got = 0;
                        if (SUCCEEDED(compR->GetText(ecReadOnly, 0, tbuf, 1099, &got))) {
                            actualText.assign(tbuf, got);
                        }
                        if (actualText != m_expectedCompText) {
                            outsideOrBroken = true; reasonCode = 2;
                        }
                    }
                    if (!outsideOrBroken && selChanged) {
                        TF_SELECTION sel = {};
                        ULONG fetched = 0;
                        if (SUCCEEDED(pic->GetSelection(ecReadOnly, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched == 1 && sel.range) {
                            LONG cmpS = 0, cmpE = 0;
                            sel.range->CompareStart(ecReadOnly, compR, TF_ANCHOR_START, &cmpS);
                            sel.range->CompareEnd(ecReadOnly, compR, TF_ANCHOR_END, &cmpE);
                            if (cmpS < 0 || cmpE > 0) { outsideOrBroken = true; reasonCode = 3; }
                            sel.range->Release();
                        }
                    }
                }
                compR->Release();
            } else {
                outsideOrBroken = true; reasonCode = 4;
            }
            if (outsideOrBroken) {
                Dbg("endedit_outside", reasonCode, textChanged ? 1 : 0);   // 1=合成が空 2=本文が合わない 3=選択が外 4=範囲が取れない
                m_liveTimer.Cancel();
                HideOverlays();
                ResetLocalFlags();
                CommitAndEndComposition(pic, /*allowSync=*/false);
                CallPipeCtx(pic, "{\"op\":\"danmyaku\",\"reason\":\"click_or_ext_edit\"}");
            }
        } else {
            m_liveTimer.Cancel();
            HideOverlays();
            if (m_canBsRevert || m_hasTypedSinceDanmyaku) {
                m_canBsRevert = false;
                m_hasTypedSinceDanmyaku = false;
                CallPipeCtx(pic, "{\"op\":\"danmyaku\",\"reason\":\"caret_move\"}");
            }
        }
        return S_OK;
    }

    // ========================================================================
    // ★v8.3 ITfTextLayoutSink — ウィンドウ移動・スクロール時のオーバーレイ追従
    // ========================================================================
    class RelayoutOverlaysSession : public ITfEditSession {
    public:
        RelayoutOverlaysSession(ChaskiV7TextService* svc, ITfContext* ctx)
            : m_ref(1), m_svc(svc), m_ctx(ctx) {
            m_svc->AddRef();
            if (m_ctx) m_ctx->AddRef();
        }
        ~RelayoutOverlaysSession() {
            if (m_ctx) m_ctx->Release();
            m_svc->Release();
        }
        STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
            if (!ppv) return E_INVALIDARG;
            *ppv = nullptr;
            if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ITfEditSession)) {
                *ppv = static_cast<ITfEditSession*>(this);
                AddRef();
                return S_OK;
            }
            return E_NOINTERFACE;
        }
        STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
        STDMETHODIMP_(ULONG) Release() override {
            LONG r = InterlockedDecrement(&m_ref);
            if (r == 0) delete this;
            return r;
        }
        STDMETHODIMP DoEditSession(TfEditCookie ec) override {
            m_svc->ExecuteRelayoutOverlays(ec, m_ctx);
            return S_OK;
        }
    private:
        LONG m_ref;
        ChaskiV7TextService* m_svc;
        ITfContext* m_ctx;
    };

    void ExecuteRelayoutOverlays(TfEditCookie ec, ITfContext* ctx) {
        if (!ctx || !m_composition || !m_hasPreedit || !m_lastOverlayResp.valid) {
            HideOverlays();
            return;
        }
        SelfEditGuard guard(m_inSelfEditDepth);
        ITfRange* cr = nullptr;
        if (FAILED(m_composition->GetRange(&cr)) || !cr) {
            HideOverlays();
            return;
        }
        UpdateOverlaysForCompositionRange(ec, ctx, cr, m_lastOverlayResp);
        cr->Release();
    }

    STDMETHODIMP OnLayoutChange(ITfContext* pic, TfLayoutCode lcode, ITfContextView*) override {
        if (m_inSelfEditDepth > 0 || !pic || pic != m_focusCtx) return S_OK;
        if (lcode == TF_LC_DESTROY) {
            Dbg("layout_destroy");
            HideOverlays();
            return S_OK;
        }
        if (lcode == TF_LC_CHANGE && m_composition && m_hasPreedit && m_lastOverlayResp.valid) {
            RelayoutOverlaysSession* rs = new RelayoutOverlaysSession(this, pic);
            HRESULT hrSes = S_OK;
            pic->RequestEditSession(m_clientId, rs, TF_ES_ASYNCDONTCARE | TF_ES_READ, &hrSes);
            rs->Release();
        }
        return S_OK;
    }

    // ========================================================================
    // ★v8.3 ITfCompartmentEventSink — 外部アプリからの IME ON/OFF 命令を受信同期
    // ========================================================================
    STDMETHODIMP OnChange(REFGUID rguid) override {
        if (m_inSelfCompartmentDepth > 0) return S_OK;
        if (IsEqualGUID(rguid, GUID_COMPARTMENT_KEYBOARD_INPUTMODE_CONVERSION) && m_convModeComp) {
            VARIANT cv;
            VariantInit(&cv);
            if (SUCCEEDED(m_convModeComp->GetValue(&cv)) && cv.vt == VT_I4 && cv.lVal != m_convModeBits) {
                m_convModeBits = (int)cv.lVal;
                char mbuf[96];
                std::snprintf(mbuf, sizeof(mbuf), "{\"op\":\"set_conv_mode\",\"bits\":%d}", m_convModeBits);
                BrainResp resp = CallPipeCtx(m_focusCtx, mbuf, 180);
                if (resp.valid) {
                    m_modeBadge = resp.modeBadge;
                    if (m_langBarBtn) m_langBarBtn->SetModeState(m_imeOpen, m_modeBadge);
                }
            }
            VariantClear(&cv);
            return S_OK;
        }
        if (!IsEqualGUID(rguid, GUID_COMPARTMENT_KEYBOARD_OPENCLOSE) || !m_openCloseComp) return S_OK;

        VARIANT v;
        VariantInit(&v);
        bool extOpen = m_imeOpen;
        if (SUCCEEDED(m_openCloseComp->GetValue(&v)) && v.vt == VT_I4) {
            extOpen = (v.lVal != 0);
        }
        VariantClear(&v);

        if (extOpen == m_imeOpen) return S_OK;

        m_liveTimer.Cancel();
        m_imeOpen = extOpen;
        if (!extOpen) {
            // 外部から IME OFF にされた場合、未確定文字を消さずに安全確定してから閉じる！
            CommitAndEndComposition(m_focusCtx, /*allowSync=*/false);
            HideOverlays();
            ResetLocalFlags();
        }
        std::string req = std::string("{\"op\":\"set_open\",\"open\":") + (extOpen ? "true" : "false") + ",\"from_ext\":true}";
        BrainResp resp = CallPipeCtx(m_focusCtx, req, 180);
        if (resp.valid) {
            m_imeOpen = resp.imeOpen;
            m_modeBadge = resp.modeBadge;
        } else {
            m_modeBadge = extOpen ? L"あ" : L"A";
        }
        if (m_langBarBtn) m_langBarBtn->SetModeState(m_imeOpen, m_modeBadge);
        return S_OK;
    }

    // ITfCompositionSink
    STDMETHODIMP OnCompositionTerminated(TfEditCookie, ITfComposition* pComposition) override {
        if (m_inSelfEditDepth > 0) return S_OK;
        if (m_composition && (!pComposition || pComposition == m_composition)) {
            Dbg("comp_terminated");
            m_liveTimer.Cancel();
            m_composition->Release();
            m_composition = nullptr;
            HideOverlays();
            ResetLocalFlags();
            CallPipeCtx(m_focusCtx, "{\"op\":\"danmyaku\",\"reason\":\"comp_terminated\"}");
        }
        return S_OK;
    }

    // ITfDisplayAttributeProvider
    STDMETHODIMP EnumDisplayAttributeInfo(IEnumTfDisplayAttributeInfo** ppEnum) override {
        if (!ppEnum) return E_INVALIDARG;
        *ppEnum = new ChaskiEnumDisplayAttr(0);
        return S_OK;
    }
    STDMETHODIMP GetDisplayAttributeInfo(REFGUID guid, ITfDisplayAttributeInfo** ppInfo) override {
        if (!ppInfo) return E_INVALIDARG;
        *ppInfo = nullptr;
        if (IsEqualGUID(guid, GUID_ChaskiV7AttrKochaku)) *ppInfo = ChaskiEnumDisplayAttr::CreateByIndex(0);
        else if (IsEqualGUID(guid, GUID_ChaskiV7AttrKassei)) *ppInfo = ChaskiEnumDisplayAttr::CreateByIndex(1);
        else if (IsEqualGUID(guid, GUID_ChaskiV7AttrFocus))  *ppInfo = ChaskiEnumDisplayAttr::CreateByIndex(2);
        else if (IsEqualGUID(guid, GUID_ChaskiV7AttrRoma))   *ppInfo = ChaskiEnumDisplayAttr::CreateByIndex(3);
        return *ppInfo ? S_OK : E_INVALIDARG;
    }

    // ITfKeyEventSink
    STDMETHODIMP OnSetFocus(BOOL) override { return S_OK; }

    STDMETHODIMP OnTestKeyDown(ITfContext* pic, WPARAM wParam, LPARAM lParam, BOOL* pfEaten) override {
        if (!pfEaten) return E_INVALIDARG;
        *pfEaten = FALSE;
        if (IsContextDisabled(pic)) return S_OK;
        if (m_hasPreedit && !m_composition) m_hasPreedit = false;
        m_keymap.ReloadIfChanged();
        std::string req;
        *pfEaten = MapKeyToRequest(wParam, lParam, req) ? TRUE : FALSE;
        // v11 診断: IME 関連の VK（0x15〜0x1F、0xE5 以上）が、どれも処理されずに素通りするとき、脳に知らせて debug_keys のログに残す
        if (!*pfEaten && ((wParam >= 0x15 && wParam <= 0x1F) || wParam >= 0xE5)) {
            char kb[128];
            std::snprintf(kb, sizeof(kb), "{\"op\":\"key_seen\",\"vk\":%u,\"scan\":%u,\"ext\":%d}",
                          (unsigned int)wParam, (unsigned int)((lParam >> 16) & 0xFF), (int)((lParam >> 24) & 1));
            CallPipeCtx(pic, kb, 60);
        }
        return S_OK;
    }

    STDMETHODIMP OnKeyDown(ITfContext* pic, WPARAM wParam, LPARAM lParam, BOOL* pfEaten) override {
        if (!pfEaten) return E_INVALIDARG;
        *pfEaten = FALSE;
        if (IsContextDisabled(pic)) return S_OK;
        if (pic && pic != m_focusCtx) AttachFocusContext(pic);
        if (m_hasPreedit && !m_composition) m_hasPreedit = false;

        m_keymap.ReloadIfChanged();
        std::string req;
        if (!MapKeyToRequest(wParam, lParam, req)) {
            bool ctrl_k = (GetKeyState(VK_CONTROL) & 0x8000) != 0;
            bool alt_k  = (GetKeyState(VK_MENU) & 0x8000) != 0;
            if (m_imeOpen && !m_hasPreedit && !m_canBsRevert && !ctrl_k && !alt_k && wParam == VK_BACK) {
                CallPipeCtx(pic, "{\"op\":\"idle_bs\"}");
            }
            return S_OK;
        }

        // 次のキーが来た瞬間に待機中の非同期ライブ変換タイマーを即キャンセル！
        m_liveTimer.Cancel();

        // ★v8.4 F16 コンボ(単語登録): 選択中文字列があればそのまま登録小窓の初期表記として渡す
        if (pic && req == "{\"op\":\"open_word_reg\"}") {
            std::wstring selTxt;
            if (!m_hasPreedit) QueryContextText(pic, nullptr, &selTxt, nullptr, nullptr);
            if (!selTxt.empty()) {
                req.pop_back();
                req += ",\"word\":\"" + JsonEscape(WideToUtf8(selTxt)) + "\"}";
            }
        }

        // 選択文字列の再変換: 未確定が空のときに変換キーが押され、文字列が選択中なら再変換へ！
        if (pic && m_imeOpen && !m_hasPreedit && req == "{\"op\":\"ikkai\"}") {
            std::wstring selTxt, surL, surR;
            QueryContextText(pic, nullptr, &selTxt, &surL, &surR);
            if (!selTxt.empty()) {
                std::string rcReq = "{\"op\":\"reconvert_selection\",\"text\":\"" + JsonEscape(WideToUtf8(selTxt)) +
                                    "\",\"sur_left\":\"" + JsonEscape(WideToUtf8(surL)) +
                                    "\",\"sur_right\":\"" + JsonEscape(WideToUtf8(surR)) + "\"}";
                BrainResp rcResp = CallPipeCtx(pic, rcReq);
                if (rcResp.valid && rcResp.replaceSelection) {
                    m_hasTypedSinceDanmyaku = true;
                    *pfEaten = TRUE;
                    ApplyBrainResponse(pic, rcResp);
                    return S_OK;
                }
            }
            // 選択がない or 逆引き不能なら通常の一改 (UNDO) へそのまま続行
            if (!surL.empty() || !surR.empty()) {
                req.pop_back();
                req += ",\"sur_left\":\"" + JsonEscape(WideToUtf8(surL)) + "\"";
                req += ",\"sur_right\":\"" + JsonEscape(WideToUtf8(surR)) + "\"}";
            }
        } else if (pic && m_imeOpen && (!m_hasPreedit || req.find("\"ikkai\"") != std::string::npos)) {
            if (!req.empty() && req.back() == '}') {
                std::wstring surL, surR;
                QueryContextText(pic, nullptr, nullptr, &surL, &surR);
                req.pop_back();
                req += ",\"sur_left\":\"" + JsonEscape(WideToUtf8(surL)) + "\"";
                req += ",\"sur_right\":\"" + JsonEscape(WideToUtf8(surR)) + "\"}";
            }
        }

        // R-123: 保留したキーが残っているときは、先にそれを脳へ送る（順序を守る）
        if (!m_heldReqs.empty()) {
            if (m_heldCtx != m_focusCtx) { m_heldReqs.clear(); m_liveTimer.CancelFlush(); }
            else if (!FlushHeld(pic)) {
                if (IsHoldableCharReq(req) && HoldKey(pic, req)) { *pfEaten = TRUE; return S_OK; }
            }
        }

        LARGE_INTEGER qf, q0, q1, q2;
        QueryPerformanceFrequency(&qf); QueryPerformanceCounter(&q0);
        BrainResp resp = CallPipeCtx(pic, req, 500);   // R-123: 260 → 500ms（起動直後・重いときの打ち切りを減らす）
        QueryPerformanceCounter(&q1);
        if (!resp.valid) {
            if (m_pipe.LastFailNoPipe()) ++m_failNoPipe; else ++m_failTimeout;
            // R-123: 脳の準備ができていない（パイプがまだ無い）ときは、文字キーを食って貯め、準備ができたら順に送り直す。
            // 生のローマ字がそのまま出るのを防ぐ。貯めるのは、IME オンの文字キーだけ（修飾キー・オフ・無効な文脈は従来どおり通す）。
            if (m_pipe.LastFailNoPipe() && IsHoldableCharReq(req) && HoldKey(pic, req)) {
                *pfEaten = TRUE;
                return S_OK;
            }
            CommitAndEndComposition(pic, /*allowSync=*/true);
            HideOverlays();
            ResetLocalFlags();
            m_needResync = true;   // v11: 脳には未確定が残っている。次に通じたとき、先に danmyaku を送る
            CallPipeCtx(pic, "{\"op\":\"danmyaku\",\"reason\":\"pipe_failure\"}", 80);
            return S_OK;
        }
        m_hasTypedSinceDanmyaku = true;
        *pfEaten = resp.eaten ? TRUE : FALSE;
        ApplyBrainResponse(pic, resp);
        if (m_failNoPipe || m_failTimeout) {   // R-123: 失敗（脳なし・時間切れ）の回数を、つながったとき、診断ログに残す（件数だけ。キーの中身は送らない）
            Dbg("key_fail", m_failNoPipe, m_failTimeout);
            m_failNoPipe = m_failTimeout = 0;
        }
        // v11 計測: 1打鍵の処理が重いとき、内訳（脳との往復／画面への反映）を、脳のログに残す（debug_keys のとき）
        QueryPerformanceCounter(&q2);
        double pipeMs = (double)(q1.QuadPart - q0.QuadPart) * 1000.0 / (double)qf.QuadPart;
        double applyMs = (double)(q2.QuadPart - q1.QuadPart) * 1000.0 / (double)qf.QuadPart;
        if (pipeMs + applyMs > 40.0) {
            char pb[160];
            std::snprintf(pb, sizeof(pb), "{\"op\":\"perf\",\"pipe_ms\":%.0f,\"apply_ms\":%.0f}", pipeMs, applyMs);
            m_pipe.Call(pb, 60);
        }
        return S_OK;
    }

    STDMETHODIMP OnTestKeyUp(ITfContext*, WPARAM, LPARAM, BOOL* pfEaten) override { if (pfEaten) *pfEaten = FALSE; return S_OK; }
    STDMETHODIMP OnKeyUp(ITfContext*, WPARAM, LPARAM, BOOL* pfEaten) override { if (pfEaten) *pfEaten = FALSE; return S_OK; }
    STDMETHODIMP OnPreservedKey(ITfContext*, REFGUID, BOOL* pfEaten) override { if (pfEaten) *pfEaten = FALSE; return S_OK; }

    void ToggleOpenFromLangBar() {
        m_liveTimer.Cancel();
        BrainResp resp = CallPipeCtx(m_focusCtx, "{\"op\":\"toggle_open\"}");
        if (resp.valid) {
            if (m_focusCtx) ApplyBrainResponse(m_focusCtx, resp);
            else { m_imeOpen = resp.imeOpen; SyncOpenCloseCompartment(); }
        }
    }

    // ---- R-123: 脳の準備ができていない間の、文字キーの保留と再送 ----
    static bool IsHoldableCharReq(const std::string& req) {
        return req.compare(0, 12, "{\"op\":\"char\"") == 0 && req.find("\"packet\":true") == std::string::npos;
    }
    bool HoldKey(ITfContext* pic, const std::string& req) {
        ULONGLONG now = GetTickCount64();
        if (!m_imeOpen || now < m_noHoldUntil) return false;
        if (!m_heldReqs.empty() && (now - m_heldSince >= HELD_MAX_MS || m_heldCtx != m_focusCtx)) {
            Dbg("held_drop", (int)m_heldReqs.size(), 0);
            m_heldReqs.clear();
            m_noHoldUntil = now + 30000;   // 脳が戻らないときは、30秒は、キーを食わず、従来どおり通す（打てなくなるのを防ぐ）
            return false;
        }
        if (m_heldReqs.size() >= HELD_MAX_KEYS) return false;
        if (m_heldReqs.empty()) { m_heldSince = now; m_heldCtx = m_focusCtx; }
        m_heldReqs.push_back(req);
        m_liveTimer.ScheduleFlush(250);
        return true;
    }
    bool FlushHeld(ITfContext* pic) {
        int n = 0;
        while (!m_heldReqs.empty()) {
            BrainResp r = CallPipeCtx(pic, m_heldReqs.front(), 500);
            if (!r.valid) return false;
            m_heldReqs.erase(m_heldReqs.begin());
            m_hasTypedSinceDanmyaku = true;
            ApplyBrainResponse(pic, r);
            ++n;
        }
        m_liveTimer.CancelFlush();
        if (n > 0) Dbg("held_flushed", n, (int)(GetTickCount64() - m_heldSince));
        return true;
    }
    static void OnHeldFlushStatic(void* ctx) {
        auto* self = reinterpret_cast<ChaskiV7TextService*>(ctx);
        if (!self || self->m_heldReqs.empty()) return;
        ULONGLONG now = GetTickCount64();
        if (!self->m_focusCtx || self->m_focusCtx != self->m_heldCtx || now - self->m_heldSince >= HELD_MAX_MS) {
            self->Dbg("held_drop", (int)self->m_heldReqs.size(), 1);
            self->m_heldReqs.clear();
            self->m_noHoldUntil = now + 30000;
            return;
        }
        if (!self->FlushHeld(self->m_focusCtx)) self->m_liveTimer.ScheduleFlush(250);
    }

    static void OnCandPickedStatic(void* ctx, int rowIdx) {
        auto* self = reinterpret_cast<ChaskiV7TextService*>(ctx);
        if (!self || !self->m_focusCtx) return;
        self->m_liveTimer.Cancel();
        char buf[64];
        std::snprintf(buf, sizeof(buf), "{\"op\":\"pick_cand\",\"index\":%d}", rowIdx);
        BrainResp resp = self->CallPipeCtx(self->m_focusCtx, buf);
        if (resp.valid) self->ApplyBrainResponse(self->m_focusCtx, resp);
    }

    static void OnCandCtxMenuStatic(void* ctx, int rowIdx, int actionId) {
        auto* self = reinterpret_cast<ChaskiV7TextService*>(ctx);
        if (!self || !self->m_focusCtx) return;
        self->m_liveTimer.Cancel();
        const char* opName = (actionId == 1) ? "pin_cand" : ((actionId == 2) ? "unpin_cand" : "forget_cand");
        char buf[96];
        std::snprintf(buf, sizeof(buf), "{\"op\":\"%s\",\"index\":%d}", opName, rowIdx);
        BrainResp resp = self->CallPipeCtx(self->m_focusCtx, buf);
        if (resp.valid && !resp.stale) self->ApplyBrainResponse(self->m_focusCtx, resp);
    }

    static void OnCandWheelStatic(void* ctx, int delta) {
        auto* self = reinterpret_cast<ChaskiV7TextService*>(ctx);
        if (!self || !self->m_focusCtx || !self->m_hasPreedit) return;
        self->m_liveTimer.Cancel();
        const char* opJson = (delta > 0) ? "{\"op\":\"prev_cand\"}" : "{\"op\":\"next_cand\"}";
        BrainResp resp = self->CallPipeCtx(self->m_focusCtx, opJson, 220);
        if (resp.valid && !resp.stale) self->ApplyBrainResponse(self->m_focusCtx, resp);
    }

    // v11: poll_live（Zenz の結果を待つ）を、別スレッドで行う。UI スレッド（アプリの入力）を、Zenz の待ちで塞がない。
    struct PollJob { std::string req; HWND hwnd; int gen; };
    // R-177: 無入力が続いた。脳に、末尾を変換結果で出すよう頼む（世代が変わっていれば、脳も結果も捨てる）
    static void OnTailIdleStatic(void* ctx) {
        auto* self = reinterpret_cast<ChaskiV7TextService*>(ctx);
        if (!self || !self->m_focusCtx || !self->m_hasPreedit || self->m_inNaoshi) return;
        PollJob* job = new PollJob();
        job->gen = self->m_idleGen;
        job->hwnd = self->m_liveTimer.m_hwnd;
        job->req = std::string("{\"op\":\"tail_idle\",\"gen\":") + std::to_string(job->gen) + ",\"ctx_id\":\"" + self->GetCtxId(self->m_focusCtx) + "\"}";
        DllAddRef();
        try {
            std::thread(&ChaskiV7TextService::PollWorker, job).detach();
        } catch (...) {
            delete job;
            DllRelease();
        }
    }
    static void PollWorker(PollJob* job) {
        BrainResp* r = new BrainResp();
        {
            PersistentPipeClient client;
            *r = client.Call(job->req, 650);
        }
        if (!job->hwnd || !PostMessageW(job->hwnd, LiveTimerWindow::WM_POLL_RESULT, (WPARAM)job->gen, (LPARAM)r)) {
            delete r;
        }
        delete job;
        DllRelease();
    }
    static void OnLiveTimerStatic(void* ctx) {
        auto* self = reinterpret_cast<ChaskiV7TextService*>(ctx);
        if (!self || !self->m_focusCtx || !self->m_hasPreedit || self->m_inNaoshi) return;
        PollJob* job = new PollJob();
        job->gen = self->m_pendingCbGen;
        job->hwnd = self->m_liveTimer.m_hwnd;
        job->req = std::string("{\"op\":\"poll_live\",\"gen\":") + std::to_string(job->gen) + ",\"ctx_id\":\"" + self->GetCtxId(self->m_focusCtx) + "\"}";
        DllAddRef();
        try {
            std::thread(&ChaskiV7TextService::PollWorker, job).detach();
        } catch (...) {
            delete job;
            DllRelease();
        }
    }
    static void OnLivePollResultStatic(void* ctx, WPARAM wp, LPARAM lp) {
        auto* self = reinterpret_cast<ChaskiV7TextService*>(ctx);
        std::unique_ptr<BrainResp> r(reinterpret_cast<BrainResp*>(lp));
        if (!self || !r || !r->valid || r->stale) return;
        // 待つ間に次の打鍵が来ていたら（世代が変わっていたら）、結果は捨てる
        if (!self->m_focusCtx || !self->m_composition || !self->m_hasPreedit || self->m_inNaoshi) return;
        if ((int)wp != self->m_pendingCbGen && (int)wp != self->m_idleGen) return;
        self->ApplyBrainResponse(self->m_focusCtx, *r);
    }

    // ========================================================================
    // 安全確定 EditSession & メイン編集 EditSession
    // ========================================================================
    class CommitEndCompSession : public ITfEditSession {
    public:
        CommitEndCompSession(ChaskiV7TextService* svc, ITfContext* ctx, ITfComposition* comp, bool isAsync = false)
            : m_ref(1), m_svc(svc), m_ctx(ctx), m_comp(comp), m_isAsync(isAsync) {
            m_svc->AddRef();
            if (m_ctx) m_ctx->AddRef();
            if (m_comp) m_comp->AddRef();
        }
        void SetAsync(bool a) { m_isAsync = a; }
        ~CommitEndCompSession() {
            if (m_comp) m_comp->Release();
            if (m_ctx) m_ctx->Release();
            m_svc->Release();
        }
        STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
            if (!ppv) return E_INVALIDARG;
            *ppv = nullptr;
            if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ITfEditSession)) {
                *ppv = static_cast<ITfEditSession*>(this);
                AddRef();
                return S_OK;
            }
            return E_NOINTERFACE;
        }
        STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
        STDMETHODIMP_(ULONG) Release() override {
            LONG r = InterlockedDecrement(&m_ref);
            if (r == 0) delete this;
            return r;
        }
        STDMETHODIMP DoEditSession(TfEditCookie ec) override {
            m_svc->ExecuteSafeCommitEnd(ec, m_ctx, m_comp, m_isAsync);
            return S_OK;
        }
    private:
        LONG m_ref;
        ChaskiV7TextService* m_svc;
        ITfContext* m_ctx;
        ITfComposition* m_comp;
        bool m_isAsync = false;
    };

    void ExecuteSafeCommitEnd(TfEditCookie ec, ITfContext* ctx, ITfComposition* comp, bool isAsync = false) {
        SelfEditGuard guard(m_inSelfEditDepth);
        if (isAsync) ++m_expectingAsyncEndEdit;
        m_expectedCompText.clear();
        if (comp && ctx) {
            ITfRange* cr = nullptr;
            if (SUCCEEDED(comp->GetRange(&cr)) && cr) {
                ClearDisplayAttribute(ec, ctx, cr);
                cr->Release();
            }
            comp->EndComposition(ec);
        }
    }

    class ApplyEditSession : public ITfEditSession {
    public:
        ApplyEditSession(ChaskiV7TextService* svc, ITfContext* ctx, const BrainResp& r, ITfRange* replaceRange, bool isAsync = false)
            : m_ref(1), m_svc(svc), m_ctx(ctx), m_resp(r), m_replaceRange(replaceRange), m_isAsync(isAsync) {
            m_svc->AddRef();
            m_ctx->AddRef();
            if (m_replaceRange) m_replaceRange->AddRef();
        }
        void SetAsync(bool a) { m_isAsync = a; }
        ~ApplyEditSession() {
            if (m_replaceRange) m_replaceRange->Release();
            m_ctx->Release();
            m_svc->Release();
        }
        STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
            if (!ppv) return E_INVALIDARG;
            *ppv = nullptr;
            if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ITfEditSession)) {
                *ppv = static_cast<ITfEditSession*>(this);
                AddRef();
                return S_OK;
            }
            return E_NOINTERFACE;
        }
        STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
        STDMETHODIMP_(ULONG) Release() override {
            LONG r = InterlockedDecrement(&m_ref);
            if (r == 0) delete this;
            return r;
        }
        STDMETHODIMP DoEditSession(TfEditCookie ec) override {
            m_svc->ExecuteEdit(ec, m_ctx, m_resp, m_replaceRange, m_isAsync);
            return S_OK;
        }
    private:
        LONG m_ref;
        ChaskiV7TextService* m_svc;
        ITfContext* m_ctx;
        BrainResp m_resp;
        ITfRange* m_replaceRange;
        bool m_isAsync = false;
    };

    void ExecuteEdit(TfEditCookie ec, ITfContext* ctx, const BrainResp& r, ITfRange* replaceRange, bool isAsync = false) {
        SelfEditGuard guard(m_inSelfEditDepth);
        if (isAsync) ++m_expectingAsyncEndEdit;

        // ====================================================================
        // ★ v8.0 巡改 (Junkai) 確定文字内インプレース編集エンジン
        // ====================================================================
        if (!r.junkaiCmd.empty()) {
            if (r.junkaiCmd == "finish_commit" || r.junkaiCmd == "finish_cancel") {
                CommitJunkaiAndReturnToEnd(ec, ctx, r.commit);
                HideOverlays();
                m_hasPreedit = false;
                m_inNaoshi = false;
                m_inJunkai = false;
                m_hasSakiyomi = false;
                return;
            }
            if (r.junkaiCmd == "commit_and_next") {
                CommitJunkaiAndReturnToEnd(ec, ctx, r.junkaiPrevCommit);
                if (!StartJunkaiCompositionAtBackOffset(ec, ctx, r.junkaiBackOffset, r.junkaiOrigLen, r.junkaiExpected)) {
                    HideOverlays();
                    m_hasPreedit = false;
                    m_inNaoshi = false;
                    m_inJunkai = false;
                    m_hasSakiyomi = false;
                    m_junkaiMismatch = true;
                    return;
                }
            } else if (r.junkaiCmd == "start") {
                if (m_composition) {
                    CommitJunkaiAndReturnToEnd(ec, ctx, L"");
                }
                if (!StartJunkaiCompositionAtBackOffset(ec, ctx, r.junkaiBackOffset, r.junkaiOrigLen, r.junkaiExpected)) {
                    HideOverlays();
                    m_hasPreedit = false;
                    m_inNaoshi = false;
                    m_inJunkai = false;
                    m_hasSakiyomi = false;
                    m_junkaiMismatch = true;
                    return;
                }
            }
            // "start" / "update" / "commit_and_next" はこのまま下の未確定描画フローへ合流し、
            // 対象語を淡藍背景＋候補窓＋「巡改 1/3」バッジで表示する！
        }

        if (r.backDelete > 0) {
            if (m_composition) {
                ITfRange* cr = nullptr;
                if (SUCCEEDED(m_composition->GetRange(&cr)) && cr) {
                    ClearDisplayAttribute(ec, ctx, cr);
                    cr->SetText(ec, 0, L"", 0);
                    cr->Release();
                }
                m_composition->EndComposition(ec);
                m_composition->Release();
                m_composition = nullptr;
            }
            TF_SELECTION sel = {};
            ULONG fetched = 0;
            if (SUCCEEDED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched == 1 && sel.range) {
                ITfRange* delR = nullptr;
                if (SUCCEEDED(sel.range->Clone(&delR)) && delR) {
                    delR->Collapse(ec, TF_ANCHOR_START);
                    LONG shifted = 0;
                    LONG want_back = (r.backDelete > 400) ? 400 : r.backDelete;   // R-97: 上限。脳は 400 字までしか送らない
                    delR->ShiftStart(ec, -want_back, &shifted, nullptr);
                    if (shifted != -want_back) m_backDeleteShort = true;   // R-97: アプリが、求めた字数だけ戻れなかった。応答のあとで脳へ知らせる
                    delR->SetText(ec, 0, L"", 0);
                    delR->Collapse(ec, TF_ANCHOR_END);
                    TF_SELECTION ns = { delR, { TF_AE_NONE, FALSE } };
                    ctx->SetSelection(ec, 1, &ns);
                    delR->Release();
                }
                sel.range->Release();
            }
        }

        if (r.moveCaret != 0 && !m_composition) {
            // R-132: 文節ジャンプ。選択（カーソル）を、字数だけ動かす（動けなければ、動けた分）
            TF_SELECTION sel = {};
            ULONG fetched = 0;
            if (SUCCEEDED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched == 1 && sel.range) {
                ITfRange* mr = nullptr;
                if (SUCCEEDED(sel.range->Clone(&mr)) && mr) {
                    LONG want = (r.moveCaret > 200) ? 200 : (r.moveCaret < -200 ? -200 : r.moveCaret);
                    LONG shifted = 0;
                    if (want < 0) {
                        mr->Collapse(ec, TF_ANCHOR_START);
                        mr->ShiftStart(ec, want, &shifted, nullptr);
                        mr->Collapse(ec, TF_ANCHOR_START);
                    } else {
                        mr->Collapse(ec, TF_ANCHOR_END);
                        mr->ShiftEnd(ec, want, &shifted, nullptr);
                        mr->Collapse(ec, TF_ANCHOR_END);
                    }
                    TF_SELECTION ns = { mr, { TF_AE_NONE, FALSE } };
                    ctx->SetSelection(ec, 1, &ns);
                    mr->Release();
                }
                sel.range->Release();
            }
        }

        if (!r.commit.empty()) {
            if (m_composition) {
                ITfRange* cr = nullptr;
                if (SUCCEEDED(m_composition->GetRange(&cr)) && cr) {
                    ClearDisplayAttribute(ec, ctx, cr);
                    cr->SetText(ec, 0, r.commit.c_str(), (LONG)r.commit.size());
                    cr->Collapse(ec, TF_ANCHOR_END);
                    TF_SELECTION ns = { cr, { TF_AE_NONE, FALSE } };
                    ctx->SetSelection(ec, 1, &ns);
                    cr->Release();
                } else {
                    InsertPlainCommitAtSelection(ec, ctx, r.commit);
                }
                m_composition->EndComposition(ec);
                m_composition->Release();
                m_composition = nullptr;
            } else {
                InsertPlainCommitAtSelection(ec, ctx, r.commit);
            }
        }

        std::wstring fullPre = r.kochaku + r.kasseiPre + r.kasseiCur + r.kasseiPost + r.roma;
        if (!fullPre.empty()) {
            ITfRange* cr = nullptr;
            if (m_composition) {
                if (FAILED(m_composition->GetRange(&cr)) || !cr) {
                    m_composition->Release();
                    m_composition = nullptr;
                }
            }
            if (!m_composition) {
                if (r.replaceSelection) {
                    StartCompositionOnSelection(ec, ctx, replaceRange);
                } else {
                    StartNewCompositionAtSelection(ec, ctx);
                }
                if (m_composition) m_composition->GetRange(&cr);
            }

            if (m_composition && cr) {
                m_expectedCompText = fullPre;
                cr->SetText(ec, 0, fullPre.c_str(), (LONG)fullPre.size());

                LONG pos = 0;
                auto applySeg = [&](const std::wstring& seg, TfGuidAtom atom) {
                    if (seg.empty() || atom == TF_INVALID_GUIDATOM) return;
                    ITfRange* sr = nullptr;
                    if (SUCCEEDED(cr->Clone(&sr)) && sr) {
                        LONG dummy = 0;
                        sr->Collapse(ec, TF_ANCHOR_START);
                        sr->ShiftEnd(ec, pos + (LONG)seg.size(), &dummy, nullptr);
                        sr->ShiftStart(ec, pos, &dummy, nullptr);
                        SetDisplayAttribute(ec, ctx, sr, atom);
                        sr->Release();
                    }
                    pos += (LONG)seg.size();
                };

                applySeg(r.kochaku,    m_atomKochaku);
                // v11: 固定した節は実線の下線、未固定の節は点線の下線にして、見分けられるようにする
                std::wstring kasseiAll = r.kasseiPre + r.kasseiCur + r.kasseiPost;
                bool usedSpans = false;
                if (!r.spans.empty() && !r.inNaoshi) {
                    std::vector<std::pair<size_t, char>> sp;
                    size_t total = 0, i = 0;
                    while (i < r.spans.size()) {
                        size_t n = 0;
                        while (i < r.spans.size() && r.spans[i] >= '0' && r.spans[i] <= '9') { n = n * 10 + (size_t)(r.spans[i] - '0'); ++i; }
                        if (i >= r.spans.size()) break;
                        sp.push_back({ n, r.spans[i] });
                        total += n; ++i;
                    }
                    if (total == kasseiAll.size()) {
                        size_t off = 0;
                        for (auto& e : sp) {
                            applySeg(kasseiAll.substr(off, e.first), e.second == 'p' ? m_atomKochaku : m_atomKassei);
                            off += e.first;
                        }
                        usedSpans = true;
                    }
                }
                if (!usedSpans) {
                    applySeg(r.kasseiPre,  m_atomKassei);
                    applySeg(r.kasseiCur,  r.inNaoshi ? m_atomFocus : m_atomKassei);
                    applySeg(r.kasseiPost, m_atomKassei);
                }
                applySeg(r.roma,       m_atomRoma);

                ITfRange* caretR = nullptr;
                if (SUCCEEDED(cr->Clone(&caretR)) && caretR) {
                    if (r.caretPos >= 0 && r.caretPos < (int)fullPre.size()) {
                        LONG dummySh = 0;
                        caretR->Collapse(ec, TF_ANCHOR_START);
                        caretR->ShiftStart(ec, (LONG)r.caretPos, &dummySh, nullptr);
                        caretR->Collapse(ec, TF_ANCHOR_START);
                    } else {
                        caretR->Collapse(ec, TF_ANCHOR_END);
                    }
                    TF_SELECTION ns = { caretR, { TF_AE_NONE, FALSE } };
                    ctx->SetSelection(ec, 1, &ns);
                    caretR->Release();
                }
                m_lastOverlayResp = r;
                UpdateOverlaysForCompositionRange(ec, ctx, cr, r);
                cr->Release();
            } else {
                if (cr) cr->Release();
                HideOverlays();
            }
        } else {
            if (m_composition) { m_dbgClear = true; }
            if (m_composition) {
                ITfRange* cr = nullptr;
                if (SUCCEEDED(m_composition->GetRange(&cr)) && cr) {
                    ClearDisplayAttribute(ec, ctx, cr);
                    cr->SetText(ec, 0, L"", 0);
                    cr->Release();
                }
                m_composition->EndComposition(ec);
                m_composition->Release();
                m_composition = nullptr;
            }
            m_lastOverlayResp = BrainResp();
            if (r.nextWord && !r.cands.empty()) ShowNextWordOverlay(ec, ctx, r);   // R-98: 組み立て中でない状態の次語予測
            else HideOverlays();
        }

        m_hasPreedit = (m_composition != nullptr);
        if (!m_hasPreedit) {
            m_expectedCompText.clear();
            m_inNaoshi = false;
            m_hasSakiyomi = false;
        }
    }

private:
    // R-98: 組み立て中でない状態（確定の直後）で、次語予測の候補の窓を、キャレットの位置に出す
    void ShowNextWordOverlay(TfEditCookie ec, ITfContext* ctx, const BrainResp& r) {
        RECT rc = {};
        bool got = false;
        TF_SELECTION sel = {};
        ULONG fetched = 0;
        if (ctx && SUCCEEDED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched == 1 && sel.range) {
            ITfContextView* view = nullptr;
            BOOL clipped = FALSE;
            if (SUCCEEDED(ctx->GetActiveView(&view)) && view) {
                if (SUCCEEDED(view->GetTextExt(ec, sel.range, &rc, &clipped)) && !clipped) {
                    if (rc.bottom <= rc.top) rc.bottom = rc.top + 20;
                    got = true;
                }
                view->Release();
            }
            sel.range->Release();
        }
        if (!got) {
            POINT cp = {};
            if (GetCaretPos(&cp)) {
                HWND fw = GetFocus();
                if (fw) ClientToScreen(fw, &cp);
                rc = { cp.x, cp.y, cp.x + 2, cp.y + 20 };
                got = true;
            }
        }
        if (!got) { HideOverlays(); return; }
        m_style.ReloadIfChanged();
        m_ghost.Hide();
        m_ruby.Hide();
        m_candWin.Show(m_d2d, m_style, rc, r.cands, r.candDescs, r.showNums, r.selIdx, r.pageCur, r.pageTotal, false);
    }

    void UpdateOverlaysForCompositionRange(TfEditCookie ec, ITfContext* ctx, ITfRange* cr, const BrainResp& r) {
        if (!ctx || !cr) { HideOverlays(); return; }

        RECT rcCompStart = {};
        bool gotStartRect = false;
        ITfRange* startR = nullptr;
        if (SUCCEEDED(cr->Clone(&startR)) && startR) {
            LONG dummy = 0;
            startR->Collapse(ec, TF_ANCHOR_START);
            if (!r.kochaku.empty()) startR->ShiftStart(ec, (LONG)r.kochaku.size(), &dummy, nullptr);
            startR->Collapse(ec, TF_ANCHOR_START);
            BOOL clippedS = FALSE;
            ITfContextView* view = nullptr;
            if (SUCCEEDED(ctx->GetActiveView(&view)) && view) {
                if (SUCCEEDED(view->GetTextExt(ec, startR, &rcCompStart, &clippedS)) && !clippedS &&
                    (rcCompStart.bottom > rcCompStart.top || rcCompStart.right >= rcCompStart.left)) {
                    if (rcCompStart.bottom <= rcCompStart.top) rcCompStart.bottom = rcCompStart.top + 20;
                    gotStartRect = true;
                }
                view->Release();
            }
            startR->Release();
        }

        RECT rcCaret = {};
        BOOL clipped = FALSE;
        bool gotRect = false;
        bool isVertical = false;
        RECT rcFrame = {};      // R-121: 入力枠（コンテキストの表示範囲、画面座標）
        bool hasFrame = false;

        ITfRange* endR = nullptr;
        if (SUCCEEDED(cr->Clone(&endR)) && endR) {
            endR->Collapse(ec, TF_ANCHOR_END);
            ITfContextView* view = nullptr;
            if (SUCCEEDED(ctx->GetActiveView(&view)) && view) {
                HRESULT hrExt = view->GetTextExt(ec, endR, &rcCaret, &clipped);
                if (FAILED(hrExt) && m_lastOvlPos != 1) { m_lastOvlPos = 1; DbgApp("ovl_pos", 1, (int)(hrExt & 0xFFFF)); }
                if (SUCCEEDED(hrExt)) {
                    if (clipped) {
                        if (m_lastOvlPos != 2) { m_lastOvlPos = 2; DbgApp("ovl_pos", 2, 0); }
                        Dbg("overlay_clipped");
                        view->Release();
                        endR->Release();
                        HideOverlays();
                        return;
                    }
                    int cw = rcCaret.right - rcCaret.left;
                    int ch = rcCaret.bottom - rcCaret.top;
                    // 縦書き検知: キャレット矩形が明確に横長 (幅 > 高さ*1.5) または全体範囲が縦長かつ複数文字
                    if (cw >= 12 && ch >= 0 && cw > std::max(6, ch) * 2) {
                        isVertical = true;
                    } else if (gotStartRect && (rcCaret.top - rcCompStart.top) > 12 && std::abs(rcCaret.left - rcCompStart.left) <= 6) {
                        isVertical = true;
                    }
                    if (rcCaret.bottom <= rcCaret.top) rcCaret.bottom = rcCaret.top + 20;
                    gotRect = true;
                }
                RECT ext = {};
                if (SUCCEEDED(view->GetScreenExt(&ext)) && ext.right > ext.left && ext.bottom > ext.top) { rcFrame = ext; hasFrame = true; }
                view->Release();
            }
            endR->Release();
        }
        if (!gotRect) {
            POINT cp = {};
            if (GetCaretPos(&cp)) {
                HWND fw = GetFocus();
                if (fw) ClientToScreen(fw, &cp);
                rcCaret = { cp.x, cp.y, cp.x + 2, cp.y + 20 };
                gotRect = true;
            }
        }

        if (!gotRect && m_lastOvlPos != 3) { m_lastOvlPos = 3; DbgApp("ovl_pos", 3, 0); }
        else if (gotRect && m_lastOvlPos != 0 && m_lastOvlPos != 4) { m_lastOvlPos = 0; DbgApp("ovl_pos", 0, 0); }
        {   // 診断のみ（表示には使わない）: 本文の字の大きさ（pt）が、TSF の属性で取れるか
            int code = 0, bv = 0;
            ITfReadOnlyProperty* prop = nullptr;
            if (SUCCEEDED(ctx->GetAppProperty(TSATTRID_Font_SizePts, &prop)) && prop) {
                VARIANT v; VariantInit(&v);
                HRESULT hv = prop->GetValue(ec, cr, &v);
                if (hv == S_OK && v.vt != VT_EMPTY) { code = 2; bv = (int)v.vt * 1000 + (v.vt == VT_I4 ? std::min((int)v.lVal, 999) : 0); }
                else code = 1;
                VariantClear(&v);
                prop->Release();
            }
            if (code != m_lastOvlFont) { m_lastOvlFont = code; DbgApp("ovl_font", code, bv); }
        }

        if (gotRect) {
            m_style.ReloadIfChanged();
            if (!r.kageji.empty() || !r.closerShadow.empty()) {
                // R-131: 影字の閉じ括弧は、予測の影字の続きに、同じ影字として並べる（折り返し・右端の切りも同じ）
                m_ghost.Show(m_d2d, m_style, rcCaret, r.kageji + r.closerShadow, r.kagejiIsReplace && !r.kageji.empty(), isVertical, r.kagejiOver, hasFrame ? &rcFrame : nullptr, std::wstring());   // 札の長さは、影字（予測語）の長さだけ。右の既存の文字の幅までは伸ばさない（旦那様 2026-12-16「付箋の長さ、予測語の長さじゃない時がある」）
            } else {
                m_ghost.Hide();
            }
            if (!r.junkaiBadge.empty()) {
                m_ruby.Show(m_d2d, m_style, gotStartRect ? rcCompStart : rcCaret, r.junkaiBadge, /*forceShow=*/true);
            } else if (m_style.showLiveRuby && !r.rubyText.empty()) {
                m_ruby.Show(m_d2d, m_style, gotStartRect ? rcCompStart : rcCaret, r.rubyText, /*forceShow=*/false);
            } else {
                m_ruby.Hide();
            }
            if (!r.cands.empty()) {
                m_candWin.Show(m_d2d, m_style, rcCaret, r.cands, r.candDescs, r.showNums, r.selIdx, r.pageCur, r.pageTotal, isVertical);
            } else {
                m_candWin.Hide();
            }
        } else {
            HideOverlays();
        }
    }

    void ResetLocalFlags() {
        m_lastOverlayResp = BrainResp();
        m_expectedCompText.clear();
        m_hasPreedit = false;
        m_inNaoshi = false;
        m_inJunkai = false;
        m_hasSakiyomi = false;
        m_canBsRevert = false;
        m_nwShown = false;
        m_nwSel = -1;
        m_nwMore = false;
        m_hasTypedSinceDanmyaku = false;
        m_junkaiReturnRightOffset = 0;
        m_junkaiMismatch = false;
    }

    // v11 診断: DLL が表示を消したり、組み立てを止めたりした理由を、脳のログへ送る（まれな出来事だけ）
    void Dbg(const char* what, int a = 0, int b = 0) {
        char buf[160];
        std::snprintf(buf, sizeof(buf), "{\"op\":\"dll_event\",\"what\":\"%s\",\"a\":%d,\"b\":%d}", what, a, b);
        m_pipe.Call(buf, 40);
    }

    std::string GetCtxId(ITfContext* ctx) const {
        char buf[64];
        std::snprintf(buf, sizeof(buf), "%lu_%p", (unsigned long)GetCurrentProcessId(), (const void*)(ctx ? ctx : m_focusCtx));
        return std::string(buf);
    }

    BrainResp CallPipeCtx(ITfContext* ctx, const std::string& reqJson, DWORD timeoutMs = 260) {
        if (m_needResync && reqJson.find("\"danmyaku\"") == std::string::npos) {
            m_needResync = false;   // 再入を防ぐため先に下ろし、失敗したら戻す
            std::string dm = "{\"op\":\"danmyaku\",\"reason\":\"resync\",\"ctx_id\":\"" + GetCtxId(ctx) + "\"}";
            BrainResp r0 = m_pipe.Call(dm, 120);
            if (!r0.valid) m_needResync = true;
        }
        if (!reqJson.empty() && reqJson.back() == '}' && reqJson.find("\"ctx_id\"") == std::string::npos) {
            std::string withCtx = reqJson;
            withCtx.pop_back();
            withCtx += ",\"ctx_id\":\"" + GetCtxId(ctx) + "\"}";
            return m_pipe.Call(withCtx, timeoutMs);
        }
        return m_pipe.Call(reqJson, timeoutMs);
    }

    // R-96（2026-12-06）: 巡改の起動は削った。この名前の部品（Junkai…）は、再変換（Ctrl+BS・変換キー）が使う専用。
    bool StartJunkaiCompositionAtBackOffset(TfEditCookie ec, ITfContext* ctx, int backOffset, int origLen, const std::wstring& expected) {
        if (!ctx || backOffset <= 0 || origLen <= 0 || backOffset < origLen || expected.empty()) return false;
        TF_SELECTION sel = {};
        ULONG fetched = 0;
        if (FAILED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) || fetched != 1 || !sel.range) {
            return false;
        }
        ITfRange* targetR = nullptr;
        if (FAILED(sel.range->Clone(&targetR)) || !targetR) {
            sel.range->Release();
            return false;
        }
        sel.range->Release();

        targetR->Collapse(ec, TF_ANCHOR_END);
        LONG shiftedS = 0;
        targetR->ShiftStart(ec, -backOffset, &shiftedS, nullptr);
        if (shiftedS != -backOffset) {
            targetR->Release();
            return false;
        }
        int rightOff = backOffset - origLen;
        if (rightOff > 0) {
            LONG shiftedE = 0;
            targetR->ShiftEnd(ec, -rightOff, &shiftedE, nullptr);
            if (shiftedE != -rightOff) {
                targetR->Release();
                return false;
            }
        }

        // ★安全検証: アプリ上の実テキストが expected と完全一致しない場合は 1 文字も触らず中断！
        wchar_t checkBuf[64] = {};
        ULONG got = 0;
        if (FAILED(targetR->GetText(ec, 0, checkBuf, 60, &got)) || std::wstring(checkBuf, got) != expected) {
            targetR->Release();
            return false;
        }

        ITfContextComposition* cc = nullptr;
        bool ok = false;
        if (SUCCEEDED(ctx->QueryInterface(IID_ITfContextComposition, (void**)&cc)) && cc) {
            if (SUCCEEDED(cc->StartComposition(ec, targetR, static_cast<ITfCompositionSink*>(this), &m_composition)) && m_composition) {
                m_junkaiReturnRightOffset = rightOff;
                m_inJunkai = true;
                ok = true;
            }
            cc->Release();
        }
        targetR->Release();
        return ok;
    }

    void CommitJunkaiAndReturnToEnd(TfEditCookie ec, ITfContext* ctx, const std::wstring& commitText) {
        if (!ctx) { m_junkaiReturnRightOffset = 0; return; }
        ITfRange* endCursor = nullptr;
        if (m_composition) {
            ITfRange* cr = nullptr;
            if (SUCCEEDED(m_composition->GetRange(&cr)) && cr) {
                ClearDisplayAttribute(ec, ctx, cr);
                if (!commitText.empty()) {
                    cr->SetText(ec, 0, commitText.c_str(), (LONG)commitText.size());
                }
                cr->Collapse(ec, TF_ANCHOR_END);
                endCursor = cr;
            }
            m_composition->EndComposition(ec);
            m_composition->Release();
            m_composition = nullptr;
        }
        if (endCursor) {
            if (m_junkaiReturnRightOffset > 0) {
                LONG sh = 0;
                endCursor->ShiftEnd(ec, m_junkaiReturnRightOffset, &sh, nullptr);
                endCursor->Collapse(ec, TF_ANCHOR_END);
            }
            TF_SELECTION ns = { endCursor, { TF_AE_NONE, FALSE } };
            ctx->SetSelection(ec, 1, &ns);
            endCursor->Release();
        }
        m_junkaiReturnRightOffset = 0;
    }

    void AttachFocusContext(ITfContext* ctx) {
        if (!ctx || ctx == m_focusCtx) return;
        DetachFocusContext();
        m_focusCtx = ctx;
        m_focusCtx->AddRef();
        ITfSource* src = nullptr;
        if (SUCCEEDED(m_focusCtx->QueryInterface(IID_ITfSource, (void**)&src)) && src) {
            src->AdviseSink(IID_ITfTextEditSink, static_cast<ITfTextEditSink*>(this), &m_textEditSinkCookie);
            src->AdviseSink(IID_ITfTextLayoutSink, static_cast<ITfTextLayoutSink*>(this), &m_layoutSinkCookie);
            src->Release();
        }
    }

    void DetachFocusContext() {
        if (m_focusCtx) {
            ITfSource* src = nullptr;
            if (SUCCEEDED(m_focusCtx->QueryInterface(IID_ITfSource, (void**)&src)) && src) {
                if (m_textEditSinkCookie != TF_INVALID_COOKIE) {
                    src->UnadviseSink(m_textEditSinkCookie);
                    m_textEditSinkCookie = TF_INVALID_COOKIE;
                }
                if (m_layoutSinkCookie != TF_INVALID_COOKIE) {
                    src->UnadviseSink(m_layoutSinkCookie);
                    m_layoutSinkCookie = TF_INVALID_COOKIE;
                }
                src->Release();
            }
            m_focusCtx->Release();
            m_focusCtx = nullptr;
        }
    }

    void CommitAndEndComposition(ITfContext* ctx, bool allowSync) {
        if (!m_composition) return;
        ITfComposition* comp = m_composition;
        m_composition = nullptr;
        m_expectedCompText.clear();
        if (ctx) {
            CommitEndCompSession* es = new CommitEndCompSession(this, ctx, comp, !allowSync);
            HRESULT hrSes = S_OK;
            if (allowSync) {
                HRESULT hr = S_OK;
                {
                    // ★TSFロック解放時の OnEndEdit まで確実に m_inSelfEditDepth > 0 を維持！
                    SelfEditGuard syncGuard(m_inSelfEditDepth);
                    hr = ctx->RequestEditSession(m_clientId, es, TF_ES_SYNC | TF_ES_READWRITE, &hrSes);
                }
                if (FAILED(hr) || hrSes == TF_E_SYNCHRONOUS) {
                    es->SetAsync(true);
                    ctx->RequestEditSession(m_clientId, es, TF_ES_ASYNCDONTCARE | TF_ES_READWRITE, &hrSes);
                }
            } else {
                es->SetAsync(true);
                ctx->RequestEditSession(m_clientId, es, TF_ES_ASYNCDONTCARE | TF_ES_READWRITE, &hrSes);
            }
            es->Release();
        }
        comp->Release();
    }

    void InsertPlainCommitAtSelection(TfEditCookie ec, ITfContext* ctx, const std::wstring& text) {
        ITfInsertAtSelection* ias = nullptr;
        if (SUCCEEDED(ctx->QueryInterface(IID_ITfInsertAtSelection, (void**)&ias)) && ias) {
            ITfRange* insR = nullptr;
            if (SUCCEEDED(ias->InsertTextAtSelection(ec, 0, text.c_str(), (LONG)text.size(), &insR)) && insR) {
                insR->Collapse(ec, TF_ANCHOR_END);
                TF_SELECTION ns = { insR, { TF_AE_NONE, FALSE } };
                ctx->SetSelection(ec, 1, &ns);
                insR->Release();
            }
            ias->Release();
        }
    }

    void StartNewCompositionAtSelection(TfEditCookie ec, ITfContext* ctx) {
        ITfContextComposition* cc = nullptr;
        ITfInsertAtSelection* ias = nullptr;
        if (SUCCEEDED(ctx->QueryInterface(IID_ITfContextComposition, (void**)&cc)) &&
            SUCCEEDED(ctx->QueryInterface(IID_ITfInsertAtSelection, (void**)&ias))) {
            ITfRange* startR = nullptr;
            if (SUCCEEDED(ias->InsertTextAtSelection(ec, TF_IAS_QUERYONLY, nullptr, 0, &startR)) && startR) {
                cc->StartComposition(ec, startR, static_cast<ITfCompositionSink*>(this), &m_composition);
                startR->Release();
            }
        }
        if (ias) ias->Release();
        if (cc) cc->Release();
    }

    void StartCompositionOnSelection(TfEditCookie ec, ITfContext* ctx, ITfRange* explicitRange) {
        ITfContextComposition* cc = nullptr;
        if (FAILED(ctx->QueryInterface(IID_ITfContextComposition, (void**)&cc)) || !cc) return;
        ITfRange* target = nullptr;
        if (explicitRange) {
            target = explicitRange;
            target->AddRef();
        } else {
            TF_SELECTION sel = {};
            ULONG fetched = 0;
            if (SUCCEEDED(ctx->GetSelection(ec, TF_DEFAULT_SELECTION, 1, &sel, &fetched)) && fetched == 1 && sel.range) {
                target = sel.range;
            }
        }
        if (target) {
            cc->StartComposition(ec, target, static_cast<ITfCompositionSink*>(this), &m_composition);
            target->Release();
        } else {
            StartNewCompositionAtSelection(ec, ctx);
        }
        cc->Release();
    }

    void QueryContextText(ITfContext* pic, ITfRange* explicitRange, std::wstring* outSel, std::wstring* outL, std::wstring* outR) {
        if (!pic) return;
        SelfEditGuard guard(m_inSelfEditDepth);
        ReadContextEditSession* rs = new ReadContextEditSession(pic, m_composition, explicitRange, outSel, outL, outR);
        HRESULT hrSes = S_OK;
        pic->RequestEditSession(m_clientId, rs, TF_ES_SYNC | TF_ES_READ, &hrSes);
        rs->Release();
    }

    void HideOverlays() {
        m_ghost.Hide();
        m_ruby.Hide();
        m_candWin.Hide();
    }

    void SetDisplayAttribute(TfEditCookie ec, ITfContext* ctx, ITfRange* range, TfGuidAtom atom) {
        ITfProperty* prop = nullptr;
        if (SUCCEEDED(ctx->GetProperty(GUID_PROP_ATTRIBUTE, &prop)) && prop) {
            VARIANT v;
            VariantInit(&v);
            v.vt = VT_I4;
            v.lVal = (LONG)atom;
            prop->SetValue(ec, range, &v);
            prop->Release();
        }
    }

    void ClearDisplayAttribute(TfEditCookie ec, ITfContext* ctx, ITfRange* range) {
        ITfProperty* prop = nullptr;
        if (SUCCEEDED(ctx->GetProperty(GUID_PROP_ATTRIBUTE, &prop)) && prop) {
            prop->Clear(ec, range);
            prop->Release();
        }
    }

    // R-107（2026-12-07）: パスワード欄の自動判定。TSF の入力スコープ（IS_PASSWORD）が付いた欄では、IME は何もしない
    // （キーを脳に送らない・記録も学習もしない）。KEYBOARD_DISABLED のコンパートメントを立てないアプリの欄の補いで、
    // 判定は、確かめられないとき（読み取りに失敗）は「パスワードでない」とする。
    // GUID_PROP_INPUTSCOPE（リンクできないので、値を直接書く）
    static constexpr GUID kGuidPropInputScope = { 0x1713dd5a, 0x68e7, 0x4a5b, { 0x9a, 0xf6, 0x59, 0x2a, 0x59, 0x5c, 0x77, 0x8d } };
    class PasswordProbeSession : public ITfEditSession {
    public:
        PasswordProbeSession(ITfContext* ctx, bool* out) : m_ref(1), m_ctx(ctx), m_out(out) { if (m_ctx) m_ctx->AddRef(); }
        ~PasswordProbeSession() { if (m_ctx) m_ctx->Release(); }
        STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
            if (!ppv) return E_INVALIDARG;
            *ppv = nullptr;
            if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_ITfEditSession)) {
                *ppv = static_cast<ITfEditSession*>(this);
                AddRef();
                return S_OK;
            }
            return E_NOINTERFACE;
        }
        STDMETHODIMP_(ULONG) AddRef() override { return InterlockedIncrement(&m_ref); }
        STDMETHODIMP_(ULONG) Release() override {
            LONG r = InterlockedDecrement(&m_ref);
            if (r == 0) delete this;
            return r;
        }
        STDMETHODIMP DoEditSession(TfEditCookie ec) override {
            *m_out = false;
            ITfProperty* prop = nullptr;
            if (FAILED(m_ctx->GetProperty(kGuidPropInputScope, &prop)) || !prop) return S_OK;
            ITfRange* rg = nullptr;
            if (SUCCEEDED(m_ctx->GetStart(ec, &rg)) && rg) {
                VARIANT v;
                VariantInit(&v);
                if (SUCCEEDED(prop->GetValue(ec, rg, &v)) && v.vt == VT_UNKNOWN && v.punkVal) {
                    ITfInputScope* is = nullptr;
                    if (SUCCEEDED(v.punkVal->QueryInterface(IID_ITfInputScope, (void**)&is)) && is) {
                        InputScope* scopes = nullptr;
                        UINT n = 0;
                        if (SUCCEEDED(is->GetInputScopes(&scopes, &n)) && scopes) {
                            for (UINT i = 0; i < n; i++) if (scopes[i] == IS_PASSWORD) *m_out = true;
                            CoTaskMemFree(scopes);
                        }
                        is->Release();
                    }
                }
                VariantClear(&v);
                rg->Release();
            }
            prop->Release();
            return S_OK;
        }
    private:
        LONG m_ref;
        ITfContext* m_ctx;
        bool* m_out;
    };

    bool IsPasswordScope(ITfContext* pic) {
        ULONGLONG now = GetTickCount64();
        if (pic == m_pwCtx && now - m_pwTick < 1500) return m_pwVal;   // 同じ欄は、1.5秒に1回だけ確かめる
        bool val = m_pwVal;
        if (pic != m_pwCtx) val = false;
        bool probe = false;
        PasswordProbeSession* es = new PasswordProbeSession(pic, &probe);
        HRESULT hrSes = E_FAIL;
        HRESULT hr = pic->RequestEditSession(m_clientId, es, TF_ES_SYNC | TF_ES_READ, &hrSes);
        es->Release();
        if (SUCCEEDED(hr) && SUCCEEDED(hrSes)) val = probe;   // 読み取れなかったときは、前の値（新しい欄なら false）
        m_pwCtx = pic;
        m_pwVal = val;
        m_pwTick = now;
        return val;
    }
    ITfContext* m_pwCtx = nullptr;   // 参照は持たない（比較だけ）
    bool m_pwVal = false;
    ULONGLONG m_pwTick = 0;

    bool IsContextDisabled(ITfContext* pic) {
        if (!pic) return true;
        ITfCompartmentMgr* cm = nullptr;
        if (FAILED(pic->QueryInterface(IID_ITfCompartmentMgr, (void**)&cm)) || !cm) return false;
        int why = 0;   // 診断: 0=有効、1=キーボード無効の区画、2=空のコンテキスト、3=パスワード欄
        auto checkComp = [&](REFGUID g, int code) {
            ITfCompartment* cp = nullptr;
            if (SUCCEEDED(cm->GetCompartment(g, &cp)) && cp) {
                VARIANT v;
                VariantInit(&v);
                if (SUCCEEDED(cp->GetValue(&v)) && v.vt == VT_I4 && v.lVal != 0 && why == 0) why = code;
                VariantClear(&v);
                cp->Release();
            }
        };
        checkComp(GUID_COMPARTMENT_KEYBOARD_DISABLED, 1);
        checkComp(GUID_COMPARTMENT_EMPTYCONTEXT, 2);
        cm->Release();
        if (why == 0 && IsPasswordScope(pic)) why = 3;
        // 診断（R-107）: 理由が変わったときだけ、脳へ1行（欄の中身は送らない）
        if (why != m_lastDisableWhy) {
            m_lastDisableWhy = why;
            Dbg("ctx_disabled", why, (int)GetCurrentProcessId());
        }
        return why != 0;
    }
    int m_lastDisableWhy = 0;

    // 診断（R-172）: アプリ名（実行ファイル名）と、数だけを脳へ送る。欄の中身は含まない
    void DbgApp(const char* what, int a, int b) {
        wchar_t path[MAX_PATH] = {};
        GetModuleFileNameW(nullptr, path, MAX_PATH);
        const wchar_t* base = wcsrchr(path, L'\\');
        base = base ? base + 1 : path;
        char app[64] = {};
        int n = 0;
        for (const wchar_t* c = base; *c && n < 40; ++c) app[n++] = (*c < 0x80 && *c >= 0x20 && *c != '"' && *c != '\\') ? (char)*c : '_';
        char buf[240];
        std::snprintf(buf, sizeof(buf), "{\"op\":\"dll_event\",\"what\":\"%s\",\"a\":%d,\"b\":%d,\"app\":\"%s\"}", what, a, b, app);
        m_pipe.Call(buf, 40);
    }
    int m_lastOvlPos = -1;   // 0=取れた、1=GetTextExt 失敗、2=clipped、3=予備も失敗（表示を消した）
    int m_lastOvlFont = -1;

    void SyncOpenCloseCompartment() {
        if (m_langBarBtn) m_langBarBtn->SetModeState(m_imeOpen, m_modeBadge);
        if (!m_threadMgr) return;
        SelfEditGuard compGuard(m_inSelfCompartmentDepth);
        ITfCompartmentMgr* cm = nullptr;
        if (SUCCEEDED(m_threadMgr->QueryInterface(IID_ITfCompartmentMgr, (void**)&cm)) && cm) {
            ITfCompartment* cp = nullptr;
            if (SUCCEEDED(cm->GetCompartment(GUID_COMPARTMENT_KEYBOARD_OPENCLOSE, &cp)) && cp) {
                VARIANT v;
                VariantInit(&v);
                v.vt = VT_I4;
                v.lVal = m_imeOpen ? 1 : 0;
                cp->SetValue(m_clientId, &v);
                cp->Release();
            }
            ITfCompartment* cpConv = nullptr;
            if (SUCCEEDED(cm->GetCompartment(GUID_COMPARTMENT_KEYBOARD_INPUTMODE_CONVERSION, &cpConv)) && cpConv) {
                VARIANT vc;
                VariantInit(&vc);
                vc.vt = VT_I4;
                vc.lVal = (LONG)m_convModeBits;
                cpConv->SetValue(m_clientId, &vc);
                cpConv->Release();
            }
            cm->Release();
        }
    }

    void ApplyBrainResponse(ITfContext* pic, const BrainResp& resp, ITfRange* replaceRange = nullptr) {
        if (resp.stale) return;
        bool oldOpen = m_imeOpen;
        std::wstring oldBadge = m_modeBadge;
        int oldConv = m_convModeBits;
        m_imeOpen      = resp.imeOpen;
        m_modeBadge    = resp.modeBadge;
        m_convModeBits = resp.conversionMode;
        m_hasPreedit  = resp.hasPreedit;
        m_inNaoshi    = resp.inNaoshi;
        m_inJunkai    = resp.inJunkai;
        m_hasSakiyomi = resp.hasSakiyomi;
        m_canBsRevert = resp.canBsRevert;
        m_nwShown = resp.nextWord && !resp.cands.empty();   // R-98
        m_nwSel   = resp.selIdx;
        m_nwMore  = resp.candTotal > (int)resp.cands.size();   // R-122: 次のページがある
        m_junkaiMismatch = false;

        if (resp.modeChanged || oldOpen != m_imeOpen || oldBadge != m_modeBadge || oldConv != m_convModeBits) SyncOpenCloseCompartment();

        if (pic) {
            ApplyEditSession* es = new ApplyEditSession(this, pic, resp, replaceRange, false);
            HRESULT hrSes = S_OK;
            HRESULT hr = S_OK;
            {
                // ★v9.2 致命バグ根治: RequestEditSession 全体 (ロック解放時の OnEndEdit 含む) を保護！
                SelfEditGuard syncGuard(m_inSelfEditDepth);
                hr = pic->RequestEditSession(m_clientId, es, TF_ES_SYNC | TF_ES_READWRITE, &hrSes);
            }
            bool syncDone = SUCCEEDED(hr) && hrSes == S_OK;
            if (FAILED(hr) || hrSes == TF_E_SYNCHRONOUS) {
                es->SetAsync(true);
                pic->RequestEditSession(m_clientId, es, TF_ES_ASYNCDONTCARE | TF_ES_READWRITE, &hrSes);
            }
            es->Release();
            // v11: 同期の編集が成功したのに、未確定の文字があるのに composition が作れなかったアプリ（一部のターミナル・読み取り専用の欄など）。
            // 脳が未確定を溜めたまま画面に何も出ない、を避けるため、その場で確定して文字をそのまま入れる（ライブ変換の表示は無くなるが、文字は落ちない）。
            bool hasText = !(resp.kochaku.empty() && resp.kasseiPre.empty() && resp.kasseiCur.empty() && resp.kasseiPost.empty() && resp.roma.empty());
            if (syncDone && hasText && !m_composition && m_applyDepth == 0 && resp.junkaiCmd.empty()) {
                Dbg("fallback_enter");
                ++m_applyDepth;
                BrainResp r2 = CallPipeCtx(pic, "{\"op\":\"enter\"}");
                if (r2.valid) ApplyBrainResponse(pic, r2);
                --m_applyDepth;
            }
        }
        if (m_dbgClear) {
            m_dbgClear = false;
            Dbg("cleared_text", resp.commit.empty() ? 0 : 1, resp.hasPreedit ? 1 : 0);   // 脳が「未確定なし」と答えたので、合成の文字を消した
        }
        if (m_backDeleteShort) {
            m_backDeleteShort = false;
            CallPipeCtx(pic, "{\"op\":\"danmyaku\",\"reason\":\"back_delete_short\"}");   // R-97: 脳と画面のずれを、断脈で止める
        }
        if (m_junkaiMismatch) {
            m_junkaiMismatch = false;
            CallPipeCtx(pic, "{\"op\":\"danmyaku\",\"reason\":\"junkai_mismatch\"}");
        }

        // 非同期ライブ変換・Zenzai 補正のコールバック待ちがあればタイマー予約
        if (resp.pendingCbMs > 0 && m_hasPreedit && !m_inNaoshi) {
            m_pendingCbGen = resp.cbGen;
            m_liveTimer.Schedule((UINT)resp.pendingCbMs);
        } else {
            m_liveTimer.Cancel();
        }
        // R-177: 末尾を読みのまま見せているとき、無入力が続いたら変換結果で出す（影字が出ている間は、脳が idle_cb_ms を 0 にする）
        if (resp.idleCbMs > 0 && m_hasPreedit && !m_inNaoshi) {
            m_idleGen = resp.cbGen;
            ULONGLONG el_ = GetTickCount64() - m_lastKeyTick;   // R-179: 脳の応答が戻った時刻でなく、最後の打鍵から数える（非同期の応答で延びない）
            UINT rem_ = (el_ >= (ULONGLONG)resp.idleCbMs) ? 1u : (UINT)((ULONGLONG)resp.idleCbMs - el_);
            m_liveTimer.ScheduleIdle(rem_);
        }
    }

    bool MapKeyToRequest(WPARAM wParam, LPARAM lParam, std::string& outReq) {
        m_lastKeyTick = GetTickCount64();   // R-179: 無入力の起点は、最後の打鍵の時刻
        bool ctrl  = (GetKeyState(VK_CONTROL) & 0x8000) != 0;
        bool alt   = (GetKeyState(VK_MENU) & 0x8000) != 0;
        bool shift = (GetKeyState(VK_SHIFT) & 0x8000) != 0;
        UINT scan  = (UINT)((lParam >> 16) & 0xFF);

        // ★v10.0 JIS @ (VK_OEM_3, scan 0x1A = 濁点「゛」) の誤爆修正:
        bool isHalfFull = (wParam == VK_KANJI || wParam == VK_OEM_AUTO || wParam == VK_OEM_ENLW ||
                           (wParam == VK_OEM_3 && scan == 0x29 && !ctrl && (alt || !shift)));
        if (isHalfFull) {
            outReq = "{\"op\":\"toggle_open\"}";
            return true;
        }
        if (wParam == VK_KANA || wParam == VK_OEM_COPY) {
            outReq = "{\"op\":\"set_open\",\"open\":true}";
            return true;
        }
        if (wParam == VK_NONCONVERT) {
            outReq = "{\"op\":\"set_open\",\"open\":false}";
            return true;
        }
        // v11: ZMK の LANG1/LANG2 は、Windows では VK_IME_ON(0x16)／VK_IME_OFF(0x1A) として届く可能性がある（未確認）
        if (wParam == 0x16) {
            outReq = "{\"op\":\"set_open\",\"open\":true}";
            return true;
        }
        if (wParam == 0x1A) {
            outReq = "{\"op\":\"set_open\",\"open\":false}";
            return true;
        }

        if (wParam == VK_CONVERT && !ctrl && !alt) {
            if (shift) return false;   // R-96: Shift+変換キーは空けておく（巡改を削った。後で連想・英単語の窓に使う）
            outReq = "{\"op\":\"ikkai\"}";
            return true;
        }

        if (m_imeOpen) {
            bool matchRevMain  = (m_keymap.rawRevertVk != 0 && wParam == m_keymap.rawRevertVk && !ctrl && !alt && !shift);
            if (matchRevMain && m_hasPreedit) {
                outReq = "{\"op\":\"raw_revert\"}";
                return true;
            }
        }

        if (!m_imeOpen) return false;

        if (m_nwShown && !ctrl && !alt) {   // R-98: 次語予測の窓が出ているとき（確定の直後も、固着の直後の組み立て中も）
            if (wParam == VK_TAB) {
                outReq = shift ? "{\"op\":\"nw_tab_prev\"}" : "{\"op\":\"nw_tab\"}";
                return true;
            }
            if (wParam == VK_RETURN && m_nwSel >= 0) {
                outReq = "{\"op\":\"nw_accept\"}";
                return true;
            }
            if (m_nwMore && wParam == VK_NEXT) {   // R-122: 次語予測のページ送り（変換の窓と同じキー）
                outReq = "{\"op\":\"nw_page_next\"}";
                return true;
            }
            if (m_nwMore && wParam == VK_PRIOR) {
                outReq = "{\"op\":\"nw_page_prev\"}";
                return true;
            }
            if (wParam == VK_ESCAPE) {
                outReq = "{\"op\":\"nw_dismiss\"}";
                return true;
            }
        }

        if (m_nwShown && m_nwSel >= 0 && ctrl && !alt && wParam == VK_DELETE) {   // R-124: 次語予測の候補を消す（ほかの窓の Ctrl+Delete と同じ）
            outReq = "{\"op\":\"nw_forget\"}";
            return true;
        }
        if (ctrl && !alt) {
            if (!m_hasPreedit && !m_inNaoshi) {   // R-132: 組み立て中でないとき。Ctrl+←/→＝文節ジャンプ、Ctrl+Shift+BS＝読点キル（周辺テキストは、脳へ、sur_left/sur_right で届く）
                if (wParam == VK_LEFT && !shift)  { outReq = "{\"op\":\"jump_prev\"}"; return true; }
                if (wParam == VK_RIGHT && !shift) { outReq = "{\"op\":\"jump_next\"}"; return true; }
                if (wParam == VK_BACK && shift)   { outReq = "{\"op\":\"kill_back\"}"; return true; }
            }
            if (wParam == VK_BACK) {
                outReq = "{\"op\":\"reconvert\"}";
                return true;
            }
            if (wParam == VK_DELETE && (m_inNaoshi || (m_hasPreedit && m_hasSakiyomi))) {
                outReq = "{\"op\":\"forget\"}";
                return true;
            }
            return false;
        }
        if (alt) return false;

        if (wParam == VK_BACK) {
            if (m_hasPreedit || m_canBsRevert) {
                outReq = "{\"op\":\"bs\"}";
                return true;
            }
            return false;
        }

        if (wParam == VK_TAB) {
            if (m_hasPreedit && m_hasSakiyomi) {
                outReq = shift ? "{\"op\":\"sakiyomi_prev\"}" : "{\"op\":\"sakiyomi\"}";
                return true;
            }
            return false;
        }

        if (wParam == VK_SPACE && shift) {
            outReq = "{\"op\":\"zenkaku_space\"}";
            return true;
        }
        if (wParam == VK_SPACE) {
            // R-94: 未確定が空でも、IME オン・設定オンなら脳へ送る（脳が全角空白を確定する。ql・qz の後は半角）。
            // 設定オフのときは、従来どおりアプリに任せる（OnTestKeyDown と OnKeyDown の食い違いを避けるため、ここで決める）
            if (m_hasPreedit || m_style.zenkakuSpaceJa) {
                outReq = "{\"op\":\"char\",\"ch\":\" \",\"vk\":32,\"scan\":57,\"shift\":false}";
                return true;
            }
            return false;
        }

        if (m_hasPreedit) {
            switch (wParam) {
                case VK_RETURN: outReq = "{\"op\":\"enter\"}"; return true;
                case VK_ESCAPE: outReq = "{\"op\":\"esc\"}"; return true;
                case VK_DELETE: outReq = "{\"op\":\"del\"}"; return true;
                case VK_HOME:   outReq = "{\"op\":\"home\"}"; return true;
                case VK_END:    outReq = "{\"op\":\"end\"}"; return true;
                case VK_DOWN:   outReq = "{\"op\":\"next_cand\"}"; return true;
                case VK_UP:     outReq = "{\"op\":\"prev_cand\"}"; return true;
                case VK_LEFT:   outReq = shift ? "{\"op\":\"shrink\"}" : "{\"op\":\"move_left\"}"; return true;
                case VK_RIGHT:  outReq = shift ? "{\"op\":\"expand\"}" : "{\"op\":\"move_right\"}"; return true;
                case VK_NEXT:   outReq = "{\"op\":\"page_next\"}"; return true;
                case VK_PRIOR:  outReq = "{\"op\":\"page_prev\"}"; return true;
                case VK_F6:     outReq = "{\"op\":\"f6\"}"; return true;
                case VK_F7:     outReq = "{\"op\":\"f7\"}"; return true;
                case VK_F8:     outReq = "{\"op\":\"f8\"}"; return true;
                case VK_F9:     outReq = "{\"op\":\"f9\"}"; return true;
                case VK_F10:    outReq = "{\"op\":\"f10\"}"; return true;
                default: break;
            }
        }

        if (wParam == VK_PACKET) {
            wchar_t uch = (wchar_t)((lParam >> 16) & 0xFFFF);
            if (uch >= 0x20 && uch != 0x7F) {
                std::wstring ws(1, uch);
                outReq = "{\"op\":\"char\",\"ch\":\"" + JsonEscape(WideToUtf8(ws)) + "\",\"packet\":true}";
                return true;
            }
            return false;
        }

        if (wParam >= VK_NUMPAD0 && wParam <= VK_NUMPAD9) {
            char d = (char)('0' + (wParam - VK_NUMPAD0));
            outReq = "{\"op\":\"char\",\"ch\":\"" + std::string(1, d) + "\",\"vk\":" + std::to_string((int)wParam) + ",\"scan\":0,\"shift\":false}";
            return true;
        }
        switch (wParam) {
            case VK_MULTIPLY: outReq = "{\"op\":\"char\",\"ch\":\"*\",\"scan\":0,\"shift\":false}"; return true;
            case VK_ADD:      outReq = "{\"op\":\"char\",\"ch\":\"+\",\"scan\":0,\"shift\":false}"; return true;
            case VK_SUBTRACT: outReq = "{\"op\":\"char\",\"ch\":\"-\",\"scan\":0,\"shift\":false}"; return true;
            case VK_DECIMAL:  outReq = "{\"op\":\"char\",\"ch\":\".\",\"scan\":0,\"shift\":false}"; return true;
            case VK_DIVIDE:   outReq = "{\"op\":\"char\",\"ch\":\"/\",\"scan\":0,\"shift\":false}"; return true;
            default: break;
        }

        BYTE ks[256] = {};
        if (!GetKeyboardState(ks)) return false;
        ks[VK_CONTROL] = 0;
        ks[VK_MENU] = 0;
        wchar_t ub[8] = {};
        HKL hkl = GetKeyboardLayout(0);
        int n = ToUnicodeEx((UINT)wParam, scan, ks, ub, 8, 0x4, hkl);
        if (n == 1 && ub[0] >= 0x21 && ub[0] <= 0x7E) {
            std::string chUtf8(1, (char)ub[0]);
            char buf[256];
            std::snprintf(buf, sizeof(buf),
                "{\"op\":\"char\",\"ch\":\"%s\",\"vk\":%u,\"scan\":%u,\"shift\":%s}",
                JsonEscape(chUtf8).c_str(), (unsigned int)wParam, (unsigned int)scan, shift ? "true" : "false");
            outReq = buf;
            return true;
        }
        // ★v10.0 JIS 109 かな盤面の全 48 物理スキャンコード (Shift+0=0x0B「を」等、ToUnicodeEx==0 を含む) を無条件送出
        bool isJisKanaScan =
            (scan >= 0x02 && scan <= 0x0D) ||
            (scan >= 0x10 && scan <= 0x1B) ||
            (scan >= 0x1E && scan <= 0x28) ||
            (scan >= 0x2B && scan <= 0x35) ||
            scan == 0x73 || scan == 0x7D;
        if (isJisKanaScan || wParam == VK_OEM_102 || wParam == VK_OEM_5) {
            char buf[192];
            std::snprintf(buf, sizeof(buf),
                "{\"op\":\"char\",\"ch\":\"\",\"vk\":%u,\"scan\":%u,\"shift\":%s}",
                (unsigned int)wParam, (unsigned int)scan, shift ? "true" : "false");
            outReq = buf;
            return true;
        }
        return false;
    }

    LONG m_ref;
    ITfThreadMgr* m_threadMgr = nullptr;
    TfClientId m_clientId = TF_CLIENTID_NULL;
    DWORD m_tmSinkCookie = TF_INVALID_COOKIE;
    DWORD m_textEditSinkCookie = TF_INVALID_COOKIE;
    DWORD m_layoutSinkCookie = TF_INVALID_COOKIE;
    DWORD m_openCloseSinkCookie = TF_INVALID_COOKIE;
    DWORD m_convModeSinkCookie  = TF_INVALID_COOKIE;
    ITfCompartment* m_openCloseComp = nullptr;
    ITfCompartment* m_convModeComp  = nullptr;
    ITfContext* m_focusCtx = nullptr;
    ITfComposition* m_composition = nullptr;
    ChaskiLangBarButton* m_langBarBtn = nullptr;

    TfGuidAtom m_atomKochaku = TF_INVALID_GUIDATOM;
    TfGuidAtom m_atomKassei  = TF_INVALID_GUIDATOM;
    TfGuidAtom m_atomFocus   = TF_INVALID_GUIDATOM;
    TfGuidAtom m_atomRoma    = TF_INVALID_GUIDATOM;

    int  m_inSelfEditDepth       = 0;
    int  m_expectingAsyncEndEdit = 0;
    int  m_applyDepth = 0;
    bool m_dbgClear = false;
    int  m_inSelfCompartmentDepth = 0;
    std::wstring m_expectedCompText;
    int  m_pendingCbGen          = 0;
    ULONGLONG m_lastKeyTick      = 0;    // R-179: 最後の打鍵の時刻
    int  m_idleGen               = -1;   // R-177: 無入力の通知を予約した世代
    BrainResp m_lastOverlayResp;
    bool m_imeOpen               = true;
    std::wstring m_modeBadge     = L"あ";
    int  m_convModeBits          = 0x0009;
    bool m_hasPreedit            = false;
    bool m_inNaoshi              = false;
    bool m_inJunkai              = false;
    bool m_hasSakiyomi           = false;
    bool m_canBsRevert           = false;
    bool m_nwShown               = false;   // R-98: 次語予測の窓が出ている
    int  m_nwSel                 = -1;
    bool m_nwMore                = false;  // R-122: 次語予測に、次のページがある
    bool m_hasTypedSinceDanmyaku = false;
    int  m_junkaiReturnRightOffset = 0;
    bool m_junkaiMismatch        = false;
    bool m_backDeleteShort       = false;   // R-97
    bool m_needResync            = false;
    // R-123: 脳の準備ができていない間に打たれた文字キー（脳が起動したら、順に送り直す）
    static const size_t HELD_MAX_KEYS = 64;
    static const ULONGLONG HELD_MAX_MS = 6000;
    std::vector<std::string> m_heldReqs;
    ULONGLONG m_heldSince = 0;
    ULONGLONG m_noHoldUntil = 0;
    ITfContext* m_heldCtx = nullptr;
    int m_failNoPipe = 0;
    int m_failTimeout = 0;

    D2DHelper       m_d2d;
    ChaskiStyle     m_style;
    ChaskiKeymap    m_keymap;
    GhostOverlay    m_ghost;
    RubyOverlay     m_ruby;
    CandWindow      m_candWin;
    LiveTimerWindow      m_liveTimer;
    PersistentPipeClient m_pipe;
};

STDMETHODIMP ChaskiLangBarButton::OnClick(TfLBIClick click, POINT, const RECT*) {
    if (click == TF_LBI_CLK_LEFT && m_svc) m_svc->ToggleOpenFromLangBar();
    return S_OK;
}

// ============================================================================
// 12. COM ClassFactory & DLL 登録 / 解除 (表示名: 「チャスキ」)
// ============================================================================
class ChaskiClassFactory : public IClassFactory {
public:
    STDMETHODIMP QueryInterface(REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (IsEqualIID(riid, IID_IUnknown) || IsEqualIID(riid, IID_IClassFactory)) {
            *ppv = static_cast<IClassFactory*>(this);
            AddRef();
            return S_OK;
        }
        return E_NOINTERFACE;
    }
    STDMETHODIMP_(ULONG) AddRef() override { DllAddRef(); return 2; }
    STDMETHODIMP_(ULONG) Release() override { DllRelease(); return 1; }
    STDMETHODIMP CreateInstance(IUnknown* pUnkOuter, REFIID riid, void** ppv) override {
        if (!ppv) return E_INVALIDARG;
        *ppv = nullptr;
        if (pUnkOuter) return CLASS_E_NOAGGREGATION;
        ChaskiV7TextService* svc = new ChaskiV7TextService();
        HRESULT hr = svc->QueryInterface(riid, ppv);
        svc->Release();
        return hr;
    }
    STDMETHODIMP LockServer(BOOL fLock) override {
        if (fLock) DllAddRef(); else DllRelease();
        return S_OK;
    }
};

static ChaskiClassFactory g_classFactory;

static std::wstring GuidToStr(REFGUID g) {
    wchar_t buf[64] = {};
    StringFromGUID2(g, buf, 64);
    return buf;
}

STDAPI DllGetClassObject(REFCLSID rclsid, REFIID riid, void** ppv) {
    if (IsEqualCLSID(rclsid, CLSID_ChaskiV7TextService)) {
        return g_classFactory.QueryInterface(riid, ppv);
    }
    return CLASS_E_CLASSNOTAVAILABLE;
}

STDAPI DllCanUnloadNow(void) {
    return (g_dllRefCount == 0) ? S_OK : S_FALSE;
}

STDAPI DllRegisterServer(void) {
    wchar_t modPath[MAX_PATH] = {};
    if (!GetModuleFileNameW(g_hInst, modPath, MAX_PATH)) return E_FAIL;

    std::wstring clsidKey = L"CLSID\\" + GuidToStr(CLSID_ChaskiV7TextService);
    HKEY hk = nullptr;
    if (RegCreateKeyExW(HKEY_CLASSES_ROOT, clsidKey.c_str(), 0, nullptr, 0, KEY_WRITE, nullptr, &hk, nullptr) != ERROR_SUCCESS)
        return E_FAIL;
    RegSetValueExW(hk, nullptr, 0, REG_SZ, (const BYTE*)CHASKI_DISPLAY_NAME, (DWORD)((std::wcslen(CHASKI_DISPLAY_NAME) + 1) * sizeof(wchar_t)));
    HKEY hkIn = nullptr;
    if (RegCreateKeyExW(hk, L"InprocServer32", 0, nullptr, 0, KEY_WRITE, nullptr, &hkIn, nullptr) == ERROR_SUCCESS) {
        RegSetValueExW(hkIn, nullptr, 0, REG_SZ, (const BYTE*)modPath, (DWORD)((std::wcslen(modPath) + 1) * sizeof(wchar_t)));
        const wchar_t* tm = L"Apartment";
        RegSetValueExW(hkIn, L"ThreadingModel", 0, REG_SZ, (const BYTE*)tm, (DWORD)((std::wcslen(tm) + 1) * sizeof(wchar_t)));
        RegCloseKey(hkIn);
    }
    RegCloseKey(hk);

    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    ITfInputProcessorProfileMgr* pm = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfInputProcessorProfileMgr, (void**)&pm)) && pm) {
        // v11: 言語一覧・入力方式の切り替えに出るアイコン。DLL と同じフォルダの chaski.ico があれば、それを使う（無ければ、DLL の中のアイコンを探す）
        std::wstring iconPath = modPath;
        {
            std::wstring dir = modPath;
            size_t sl = dir.find_last_of(L"\\/");
            if (sl != std::wstring::npos) {
                std::wstring ico = dir.substr(0, sl + 1) + L"chaski.ico";
                if (GetFileAttributesW(ico.c_str()) != INVALID_FILE_ATTRIBUTES) iconPath = ico;
            }
        }
        pm->RegisterProfile(
            CLSID_ChaskiV7TextService,
            MAKELANGID(LANG_JAPANESE, SUBLANG_DEFAULT),
            GUID_ChaskiV7Profile,
            CHASKI_DISPLAY_NAME,
            (ULONG)std::wcslen(CHASKI_DISPLAY_NAME),
            iconPath.c_str(),
            (ULONG)iconPath.size(),
            0, nullptr, 0, TRUE, 0
        );
        pm->Release();
    }

    ITfCategoryMgr* cm = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfCategoryMgr, (void**)&cm)) && cm) {
        // v11: 普通の日本語 IME と同じ分類で登録する。以前は、自作の GUID（実際は、キーボードと、イマーシブ対応の値の重複）だった。
        // 登録するのは、実装している機能だけ（入力モードの compartment、通知領域、イマーシブ対応）。COM レス・UI 要素は、実装していないので、登録しない。
        const GUID cats[] = {
            GUID_TFCAT_TIP_KEYBOARD,
            GUID_TFCAT_DISPLAYATTRIBUTEPROVIDER,
            GUID_TFCAT_TIPCAP_IMMERSIVESUPPORT,
            GUID_TFCAT_TIPCAP_SYSTRAYSUPPORT,
            GUID_TFCAT_TIPCAP_INPUTMODECOMPARTMENT,
        };
        for (const GUID& c : cats) {
            cm->RegisterCategory(CLSID_ChaskiV7TextService, c, CLSID_ChaskiV7TextService);
        }
        cm->Release();
    }
    CoUninitialize();
    return S_OK;
}

STDAPI DllUnregisterServer(void) {
    CoInitializeEx(nullptr, COINIT_APARTMENTTHREADED);
    ITfCategoryMgr* cm = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_CategoryMgr, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfCategoryMgr, (void**)&cm)) && cm) {
        const GUID cats[] = {
            GUID_TFCAT_TIP_KEYBOARD,
            GUID_TFCAT_DISPLAYATTRIBUTEPROVIDER,
            GUID_TFCAT_TIPCAP_IMMERSIVESUPPORT,
            GUID_TFCAT_TIPCAP_SYSTRAYSUPPORT,
            GUID_TFCAT_TIPCAP_INPUTMODECOMPARTMENT,
            GUID_CHASKI_IMMERSIVE,    // 以前の版が登録した、自作の分類も、外す
            GUID_CHASKI_SYSTRAY,
        };
        for (const GUID& c : cats) {
            cm->UnregisterCategory(CLSID_ChaskiV7TextService, c, CLSID_ChaskiV7TextService);
        }
        cm->Release();
    }
    ITfInputProcessorProfileMgr* pm = nullptr;
    if (SUCCEEDED(CoCreateInstance(CLSID_TF_InputProcessorProfiles, nullptr, CLSCTX_INPROC_SERVER,
                                   IID_ITfInputProcessorProfileMgr, (void**)&pm)) && pm) {
        pm->UnregisterProfile(CLSID_ChaskiV7TextService, MAKELANGID(LANG_JAPANESE, SUBLANG_DEFAULT), GUID_ChaskiV7Profile, 0);
        pm->Release();
    }
    CoUninitialize();

    std::wstring clsidKey = L"CLSID\\" + GuidToStr(CLSID_ChaskiV7TextService);
    RegDeleteTreeW(HKEY_CLASSES_ROOT, clsidKey.c_str());
    return S_OK;
}

BOOL WINAPI DllMain(HINSTANCE hinst, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        g_hInst = hinst;
        DisableThreadLibraryCalls(hinst);
    }
    return TRUE;
}
