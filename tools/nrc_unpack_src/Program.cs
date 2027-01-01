// NrcUnpack (RocoTactics Lite): 基于 rocom-parse/scripts/unpack 与 CUE4Parse (rocom 分支)
// 专用于从《洛克王国:世界》本地 Paks 目录或 .apk 快速提取数据表与协议描述符（原始字节）。
//
// 默认仅提取 NRC/Content/ScriptC/Data/Bin/ 与 NRC/Content/ScriptC/Data/PB/，
// 不解码三维美术与纹理，秒级完成，可独立打包为 Windows 单文件 exe。

using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text;
using CUE4Parse.Compression;
using CUE4Parse.Encryption.Aes;
using CUE4Parse.FileProvider;
using CUE4Parse.FileProvider.Objects;
using CUE4Parse.FileProvider.Vfs;
using CUE4Parse.UE4.Objects.Core.Misc;
using CUE4Parse.UE4.Versions;
using CUE4Parse.UE4.VirtualFileSystem;
using Serilog;
using Serilog.Events;

Console.OutputEncoding = Encoding.UTF8;
Console.InputEncoding = Encoding.UTF8;

const string DefaultAes = "0x34254D23E47299B3B7F6C4CFDE9BD0688703446D9D8F37B2EBDDDE5B06ED5ADF";
const string Usage = """
    用法: NrcUnpack --paks <Paks目录或.apk> --out <输出目录> [选项]

    选项:
      --paks <path>     游戏 Paks 目录（含 *.pak）或安卓 .apk（必填）
      --out <dir>       输出根目录（必填，--list 时可省）
      --aes <key>       AES 主密钥（64 位十六进制或 @文件；省略则使用内置当前版本密钥）
      --aes-file <path> 从文件读取 AES 密钥
      --filter <prefix> 只导出虚拟路径以此前缀开头的文件（可重复）
                        未指定时默认导出 NRC/Content/ScriptC/Data/Bin/ 与 NRC/Content/ScriptC/Data/PB/
      --all             不应用默认过滤，导出全部非包体原始文件
      --cache <dir>     Oodle/zlib-ng 原生解压库缓存目录
      -j <n>            并行度，默认 CPU 核数
      --force           忽略增量时间戳，强制覆盖导出
      --list [substr]   只列出匹配的虚拟路径，不写盘
      -h, --help        显示帮助
    """;

string[] defaultFilters = [
    "NRC/Content/ScriptC/Data/Bin/",
    "NRC/Content/ScriptC/Data/PB/",
];

string? paksPath = null;
string? outDir = null;
string aesArg = DefaultAes;
string? cacheDir = null;
string? listFilter = null;
var parallelism = Math.Max(1, Environment.ProcessorCount);
var force = false;
var listOnly = false;
var noDefaultFilter = false;
var filters = new List<string>();

for (var i = 0; i < args.Length; i++)
{
    switch (args[i])
    {
        case "--paks": paksPath = Next(ref i); break;
        case "--out": outDir = Path.GetFullPath(Next(ref i)); break;
        case "--aes": aesArg = Next(ref i); break;
        case "--aes-file": aesArg = "@" + Next(ref i); break;
        case "--cache": cacheDir = Path.GetFullPath(Next(ref i)); break;
        case "-j": parallelism = Math.Max(1, int.Parse(Next(ref i))); break;
        case "--filter": filters.Add(Next(ref i).TrimStart('/')); break;
        case "--all": noDefaultFilter = true; break;
        case "--force": force = true; break;
        case "--list":
            listOnly = true;
            if (i + 1 < args.Length && !args[i + 1].StartsWith("--")) listFilter = args[++i];
            break;
        case "-h" or "--help":
            Console.WriteLine(Usage);
            return 0;
        default:
            return Fail($"未知参数: {args[i]}\n{Usage}");
    }
}

if (string.IsNullOrWhiteSpace(paksPath))
    return Fail($"缺少 --paks 参数\n{Usage}");
if (!listOnly && string.IsNullOrWhiteSpace(outDir))
    return Fail($"缺少 --out 参数\n{Usage}");

var aesKey = aesArg.StartsWith('@') ? File.ReadAllText(aesArg[1..]).Trim() : aesArg;
aesKey = string.Concat(aesKey.Where(c => !char.IsWhiteSpace(c)));
var aesHex = aesKey.StartsWith("0x", StringComparison.OrdinalIgnoreCase) ? aesKey[2..] : aesKey;
if (aesHex.Length != 64 || !aesHex.All(Uri.IsHexDigit))
    return Fail($"AES 密钥须为 64 位十六进制，实际拿到 {aesHex.Length} 位");

Log.Logger = new LoggerConfiguration()
    .MinimumLevel.Is(LogEventLevel.Warning)
    .WriteTo.Console()
    .CreateLogger();

// Oodle / zlib-ng 原生解压库：优先复用程序同目录（离线可用），其次使用缓存目录（缺失时自动下载）
var localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
var fallbackCache = string.IsNullOrWhiteSpace(localAppData)
    ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".cache", "nrc-unpack")
    : Path.Combine(localAppData, "RocoTactics", "cache", "nrc-unpack");
cacheDir ??= fallbackCache;
Directory.CreateDirectory(cacheDir);

string ResolveNativeLib(string fileName)
{
    var bundled = Path.Combine(AppContext.BaseDirectory, fileName);
    if (File.Exists(bundled)) return bundled;
    return Path.Combine(cacheDir, fileName);
}

try { OodleHelper.Initialize(ResolveNativeLib(OodleHelper.OodleFileName)); }
catch (Exception e) { Console.Error.WriteLine($"[warn] Oodle 初始化失败(若 pak 未用 oodle 压缩可忽略): {e.Message}"); }
try { ZlibHelper.Initialize(ResolveNativeLib(ZlibHelper.DllName)); }
catch (Exception e) { Console.Error.WriteLine($"[warn] zlib-ng 初始化失败(若 pak 未用 zlib 压缩可忽略): {e.Message}"); }

var version = new VersionContainer(EGame.GAME_RocoKingdomWorld);
AbstractVfsFileProvider provider;
if (File.Exists(paksPath) && paksPath.EndsWith(".apk", StringComparison.OrdinalIgnoreCase))
    provider = new ApkFileProvider(paksPath, versions: version, pathComparer: StringComparer.OrdinalIgnoreCase);
else if (Directory.Exists(paksPath))
    provider = new DefaultFileProvider(paksPath, SearchOption.AllDirectories, version, StringComparer.OrdinalIgnoreCase);
else
    return Fail($"--paks 路径不存在: {paksPath}");

var sw = Stopwatch.StartNew();
provider.Initialize();
provider.SubmitKey(new FGuid(), new FAesKey(aesHex));
if (provider.Files.Count == 0)
    return Fail("挂载后没有任何文件：请检查 --paks 路径是否包含游戏 .pak 文件，以及 AES 密钥是否正确");

Console.WriteLine($"MOUNTED {provider.MountedVfs.Count} {provider.Files.Count}");
var unloaded = provider.UnloadedVfs.Where(r => r.HasDirectoryIndex).ToList();
Console.WriteLine($"UNLOADED {unloaded.Count}");
Console.WriteLine($"挂载 {provider.MountedVfs.Count} 个包（未挂载 {unloaded.Count} 个），共 {provider.Files.Count} 个文件 ({sw.ElapsedMilliseconds}ms)");
if (unloaded.Count > 0)
{
    Console.Error.WriteLine($"[warn] 有 {unloaded.Count} 个 pak 包未能挂载（可能是游戏启用了新版加密算法或密钥变更）：");
    foreach (var u in unloaded.Take(15))
        Console.Error.WriteLine($"[warn]   未挂载: {Path.GetFileName(u.Path)}");
    if (unloaded.Count > 15)
        Console.Error.WriteLine($"[warn]   ... 共 {unloaded.Count} 个未挂载");
}

var activeFilters = filters.Count > 0
    ? filters.ToArray()
    : (noDefaultFilter ? [] : defaultFilters);

var jobs = new List<(GameFile File, string OutPath)>();
var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
var srcMtimeCache = new ConcurrentDictionary<string, DateTime>();
var skipped = 0;

foreach (var candidate in provider.Files.Values)
{
    var rel = candidate.Path.TrimStart('/');
    if (activeFilters.Length > 0 && !activeFilters.Any(f => rel.StartsWith(f, StringComparison.OrdinalIgnoreCase)))
        continue;
    if (!seen.Add(candidate.Path))
        continue;
    var file = provider.Files[candidate.Path];
    var dest = outDir is null ? rel : Path.Combine(outDir, rel);
    if (!listOnly && !force && IsUpToDate(dest, file))
        skipped++;
    else
        jobs.Add((file, dest));
}

if (listOnly)
{
    foreach (var j in jobs.Where(j => listFilter is null || j.File.Path.Contains(listFilter, StringComparison.OrdinalIgnoreCase))
                          .OrderBy(j => j.File.Path))
    {
        Console.WriteLine(j.File.Path);
    }
    Console.WriteLine($"共 {jobs.Count} 项");
    return 0;
}

Console.WriteLine($"TOTAL {jobs.Count} {skipped}");
Console.WriteLine($"待导出 {jobs.Count} 项，跳过 {skipped} 项，并行度 {parallelism}");

var done = 0;
var ok = 0;
var errors = new ConcurrentBag<string>();
sw.Restart();

Parallel.ForEach(jobs, new ParallelOptions { MaxDegreeOfParallelism = parallelism }, job =>
{
    try
    {
        var dir = Path.GetDirectoryName(job.OutPath);
        if (!string.IsNullOrEmpty(dir))
            Directory.CreateDirectory(dir);
        File.WriteAllBytes(job.OutPath, job.File.Read());
        Interlocked.Increment(ref ok);
    }
    catch (Exception e)
    {
        errors.Add($"{job.File.Path}: {e.Message}");
    }
    var d = Interlocked.Increment(ref done);
    if (d % 100 == 0 || d == jobs.Count)
        Console.WriteLine($"PROGRESS {d} {jobs.Count}");
});

Console.WriteLine($"DONE {ok} {skipped} {errors.Count}");
Console.WriteLine($"完成 ({sw.Elapsed.TotalSeconds:F1}s): 成功 {ok}，跳过 {skipped}，失败 {errors.Count}");
foreach (var err in errors.Take(20))
    Console.Error.WriteLine($"[err] {err}");
if (errors.Count > 20)
    Console.Error.WriteLine($"[err] ... 共 {errors.Count} 个失败");

return errors.IsEmpty ? 0 : 2;

bool IsUpToDate(string path, GameFile file)
{
    var outInfo = new FileInfo(path);
    if (!outInfo.Exists) return false;
    var srcPath = (file as VfsEntry)?.Vfs.Path;
    return outInfo.LastWriteTimeUtc >= SourceMtime(srcPath is not null && File.Exists(srcPath) ? srcPath : paksPath!);
}

DateTime SourceMtime(string path) => srcMtimeCache.GetOrAdd(path, static p =>
{
    try { return File.GetLastWriteTimeUtc(p); }
    catch { return DateTime.MaxValue; }
});

string Next(ref int i)
{
    if (i + 1 >= args.Length)
    {
        Console.Error.WriteLine($"{args[i]} 缺少参数值\n{Usage}");
        Environment.Exit(1);
    }
    return args[++i];
}

static int Fail(string msg)
{
    Console.Error.WriteLine(msg);
    return 1;
}
