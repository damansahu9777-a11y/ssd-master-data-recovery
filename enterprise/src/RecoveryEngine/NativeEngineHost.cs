using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;
using PartitionDataRecovery.SharedModels;

namespace PartitionDataRecovery.RecoveryEngine;

public sealed class NativeEngineSafeHandle : SafeHandleZeroOrMinusOneIsInvalid
{
    public NativeEngineSafeHandle() : base(ownsHandle: true) { }

    internal NativeEngineSafeHandle(nint existingHandle) : base(ownsHandle: true)
    {
        SetHandle(existingHandle);
    }

    protected override bool ReleaseHandle()
    {
        NativeMethods.pdr_engine_destroy(handle);
        return true;
    }
}

public sealed class NativeReaderSafeHandle : SafeHandleZeroOrMinusOneIsInvalid
{
    public NativeReaderSafeHandle() : base(ownsHandle: true) { }

    public NativeReaderSafeHandle(nint existingHandle) : base(ownsHandle: true)
    {
        SetHandle(existingHandle);
    }

    protected override bool ReleaseHandle()
    {
        NativeMethods.pdr_reader_close(handle);
        return true;
    }
}

public sealed record SignatureHitDto(ulong Offset, int SignatureId);

public interface INativeEngineHost : IDisposable
{
    bool IsAvailable { get; }
    uint? AbiVersion { get; }
    string? EngineVersion { get; }
    string? LoadedLibraryPath { get; }
    string? LoadError { get; }
    NativeEngineSafeHandle GetEngineHandle();
    string GetLastErrorMessage();
    Result<long> CountZeroBlocks(ReadOnlySpan<byte> data, int blockSize = 4096);
    Result<IReadOnlyList<SignatureHitDto>> ScanSignatures(byte[] data, IReadOnlyList<(int Id, byte[] Pattern)> patterns, int stride = 512, int maxHits = 65536);
    Result<string> ComputeSha256(byte[] data);
    Result<string> ComputeSha256File(string path);
}

public sealed class NativeEngineHost : INativeEngineHost
{
    private static readonly Lock ResolverLock = new();
    private static bool _resolverInstalled;
    private static string? _resolvedPath;

    private NativeEngineSafeHandle? _engineHandle;
    private bool _disposed;

    public bool IsAvailable { get; private set; }
    public uint? AbiVersion { get; private set; }
    public string? EngineVersion { get; private set; }
    public string? LoadedLibraryPath { get; private set; }
    public string? LoadError { get; private set; }

    public NativeEngineHost(string? explicitLibraryPath = null)
    {
        EnsureResolverInstalled(explicitLibraryPath);
        Initialize();
    }

    private static IEnumerable<string> GetCandidateLibraryPaths(string? explicitPath)
    {
        if (!string.IsNullOrWhiteSpace(explicitPath))
        {
            yield return explicitPath;
        }

        string fileName = RuntimeInformation.IsOSPlatform(OSPlatform.Windows)
            ? "pdr_recovery_engine.dll"
            : RuntimeInformation.IsOSPlatform(OSPlatform.OSX)
                ? "libpdr_recovery_engine.dylib"
                : "libpdr_recovery_engine.so";

        string baseDir = AppContext.BaseDirectory;
        yield return Path.Combine(baseDir, fileName);
        yield return Path.Combine(baseDir, "native", fileName);
        yield return Path.Combine(baseDir, "native", "build-release", fileName);

        // Walk upward to discover enterprise/native/build-release during dev/test runs.
        var dir = new DirectoryInfo(baseDir);
        for (int i = 0; i < 8 && dir is not null; i++, dir = dir.Parent)
        {
            yield return Path.Combine(dir.FullName, "native", "build-release", fileName);
            yield return Path.Combine(dir.FullName, "native", "build", "Release", fileName);
            yield return Path.Combine(dir.FullName, "enterprise", "native", "build-release", fileName);
        }
    }

    private static void EnsureResolverInstalled(string? explicitPath)
    {
        lock (ResolverLock)
        {
            if (_resolverInstalled) return;
            NativeLibrary.SetDllImportResolver(typeof(NativeMethods).Assembly, (name, _, _) =>
            {
                if (name != NativeMethods.LibraryName) return nint.Zero;
                foreach (var candidate in GetCandidateLibraryPaths(explicitPath))
                {
                    if (File.Exists(candidate) && NativeLibrary.TryLoad(candidate, out var handle))
                    {
                        _resolvedPath = candidate;
                        return handle;
                    }
                }
                return nint.Zero;
            });
            _resolverInstalled = true;
        }
    }

    private void Initialize()
    {
        try
        {
            uint abi = NativeMethods.pdr_get_abi_version();
            if (abi != AppVersionInfo.CurrentNativeAbiVersion)
            {
                LoadError = $"Native ABI version mismatch. Expected {AppVersionInfo.CurrentNativeAbiVersion}, got {abi}.";
                return;
            }
            string engVer = Marshal.PtrToStringUTF8(NativeMethods.pdr_get_engine_version()) ?? "unknown";
            int st = NativeMethods.pdr_engine_create(out nint raw);
            if ((NativeStatus)st != NativeStatus.Ok || raw == nint.Zero)
            {
                LoadError = $"pdr_engine_create failed: {(NativeStatus)st} ({GetLastErrorMessage()})";
                return;
            }
            _engineHandle = new NativeEngineSafeHandle(raw);
            AbiVersion = abi;
            EngineVersion = engVer;
            LoadedLibraryPath = _resolvedPath ?? NativeMethods.LibraryName;
            IsAvailable = true;
        }
        catch (DllNotFoundException ex)
        {
            LoadError = $"Native engine library not found: {ex.Message}";
        }
        catch (EntryPointNotFoundException ex)
        {
            LoadError = $"Native engine ABI entry point missing: {ex.Message}";
        }
        catch (BadImageFormatException ex)
        {
            LoadError = $"Native engine architecture mismatch (expected x64): {ex.Message}";
        }
    }

    public NativeEngineSafeHandle GetEngineHandle()
    {
        ObjectDisposedException.ThrowIf(_disposed, this);
        if (!IsAvailable || _engineHandle is null || _engineHandle.IsInvalid)
        {
            throw new InvalidOperationException(LoadError ?? "Native recovery engine is unavailable.");
        }
        return _engineHandle;
    }

    public string GetLastErrorMessage()
    {
        try
        {
            nint ptr = NativeMethods.pdr_last_error_message();
            return ptr == nint.Zero ? string.Empty : (Marshal.PtrToStringUTF8(ptr) ?? string.Empty);
        }
        catch (DllNotFoundException)
        {
            return "Native library not loaded.";
        }
    }

    public Result<long> CountZeroBlocks(ReadOnlySpan<byte> data, int blockSize = 4096)
    {
        if (!IsAvailable) return Result<long>.Fail("NATIVE_UNAVAILABLE", LoadError ?? "Native engine unavailable.");
        if (blockSize <= 0) return Result<long>.Fail("INVALID_ARG", "blockSize must be positive.");
        byte[] arr = data.ToArray();
        long count = NativeMethods.pdr_count_zero_blocks(arr, (nuint)arr.Length, (nuint)blockSize);
        return Result<long>.Ok(count);
    }

    public unsafe Result<IReadOnlyList<SignatureHitDto>> ScanSignatures(
        byte[] data,
        IReadOnlyList<(int Id, byte[] Pattern)> patterns,
        int stride = 512,
        int maxHits = 65536)
    {
        if (!IsAvailable) return Result<IReadOnlyList<SignatureHitDto>>.Fail("NATIVE_UNAVAILABLE", LoadError ?? "Native engine unavailable.");
        if (data.Length == 0 || patterns.Count == 0 || maxHits <= 0) return Result<IReadOnlyList<SignatureHitDto>>.Ok([]);

        var pins = new GCHandle[patterns.Count];
        try
        {
            byte** patPtrs = stackalloc byte*[patterns.Count];
            nuint* patLens = stackalloc nuint[patterns.Count];
            int* sigIds = stackalloc int[patterns.Count];
            for (int i = 0; i < patterns.Count; i++)
            {
                pins[i] = GCHandle.Alloc(patterns[i].Pattern, GCHandleType.Pinned);
                patPtrs[i] = (byte*)pins[i].AddrOfPinnedObject();
                patLens[i] = (nuint)patterns[i].Pattern.Length;
                sigIds[i] = patterns[i].Id;
            }

            var hitBuf = new NativeMethods.PdrSignatureHit[maxHits];
            long found;
            fixed (byte* pData = data)
            fixed (NativeMethods.PdrSignatureHit* pHits = hitBuf)
            {
                found = NativeMethods.pdr_scan_signatures(
                    pData, (nuint)data.Length, patPtrs, patLens, sigIds,
                    (nuint)patterns.Count, (nuint)Math.Max(1, stride), pHits, (nuint)maxHits);
            }

            var results = new List<SignatureHitDto>((int)Math.Max(0, found));
            for (int i = 0; i < found; i++)
            {
                results.Add(new SignatureHitDto(hitBuf[i].Offset, hitBuf[i].SigId));
            }
            return Result<IReadOnlyList<SignatureHitDto>>.Ok(results);
        }
        finally
        {
            foreach (var h in pins)
            {
                if (h.IsAllocated) h.Free();
            }
        }
    }

    public Result<string> ComputeSha256(byte[] data)
    {
        if (!IsAvailable) return Result<string>.Fail("NATIVE_UNAVAILABLE", LoadError ?? "Native engine unavailable.");
        byte[] hex = new byte[65];
        int st = NativeMethods.pdr_sha256_buffer(data, (nuint)data.Length, hex);
        if ((NativeStatus)st != NativeStatus.Ok)
        {
            return Result<string>.Fail(((NativeStatus)st).ToString(), GetLastErrorMessage());
        }
        return Result<string>.Ok(NativeMethods.DecodeFixedUtf8(hex));
    }

    public Result<string> ComputeSha256File(string path)
    {
        if (!IsAvailable) return Result<string>.Fail("NATIVE_UNAVAILABLE", LoadError ?? "Native engine unavailable.");
        byte[] hex = new byte[65];
        int st = NativeMethods.pdr_sha256_file(path, hex);
        if ((NativeStatus)st != NativeStatus.Ok)
        {
            return Result<string>.Fail(((NativeStatus)st).ToString(), GetLastErrorMessage());
        }
        return Result<string>.Ok(NativeMethods.DecodeFixedUtf8(hex));
    }

    public void Dispose()
    {
        if (_disposed) return;
        _disposed = true;
        _engineHandle?.Dispose();
        _engineHandle = null;
    }
}
