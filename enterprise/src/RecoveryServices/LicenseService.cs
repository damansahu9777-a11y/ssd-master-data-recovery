using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using PartitionDataRecovery.Database;
using PartitionDataRecovery.SharedModels;

namespace PartitionDataRecovery.RecoveryServices;

public sealed record LicensePayload(
    string KeyId,
    string Licensee,
    string Edition,
    DateTimeOffset? ExpiresAt);

public interface ILicenseService
{
    LicenseStateDto GetCurrentState();
    Result<LicenseStateDto> ActivateSignedLicense(string signedLicenseToken);
    void ClearLicense();
}

/// <summary>
/// Offline ECDSA P-256 license verification framework.
/// Never accepts forged or unsigned keys and never bypasses verification.
/// </summary>
public sealed class EcdsaLicenseService : ILicenseService
{
    private readonly IRecoveryDatabase _db;
    private readonly string? _trustedPublicKeyPem;

    public EcdsaLicenseService(IRecoveryDatabase db, string? trustedPublicKeyPem = null)
    {
        _db = db;
        _trustedPublicKeyPem = trustedPublicKeyPem;
    }

    public LicenseStateDto GetCurrentState()
    {
        var saved = _db.LoadLicenseBlob();
        if (saved is null || string.IsNullOrWhiteSpace(saved.Value.Blob))
        {
            return new LicenseStateDto(
                LicenseStatus.Unlicensed,
                string.Empty,
                "Enterprise",
                string.Empty,
                null,
                "No signed license activated. Running in read-only evaluation mode.");
        }

        var verify = VerifyToken(saved.Value.Blob);
        if (verify.IsSuccess && verify.Value is not null)
        {
            return verify.Value;
        }
        return new LicenseStateDto(
            LicenseStatus.InvalidSignature,
            saved.Value.Licensee,
            saved.Value.Edition,
            saved.Value.KeyId,
            saved.Value.ExpiresAt,
            verify.Error?.Message ?? "Stored license failed signature validation.");
    }

    public Result<LicenseStateDto> ActivateSignedLicense(string signedLicenseToken)
    {
        var result = VerifyToken(signedLicenseToken);
        if (result.IsFailure || result.Value is null)
        {
            _db.AppendAuditLog("License", "ActivationRejected", "Warning", result.Error?.Message ?? "Invalid license");
            return result;
        }
        var dto = result.Value;
        _db.SaveLicenseBlob(dto.Licensee, dto.Edition, dto.KeyId, signedLicenseToken.Trim(), dto.Status, dto.ExpiresAt);
        _db.AppendAuditLog("License", "Activated", "Information", $"Activated license '{dto.KeyId}' for {dto.Licensee}.");
        return Result<LicenseStateDto>.Ok(dto);
    }

    public void ClearLicense()
    {
        _db.SaveLicenseBlob(string.Empty, "Enterprise", string.Empty, string.Empty, LicenseStatus.Unlicensed, null);
        _db.AppendAuditLog("License", "Cleared", "Information", "Stored license removed.");
    }

    private Result<LicenseStateDto> VerifyToken(string token)
    {
        if (string.IsNullOrWhiteSpace(_trustedPublicKeyPem))
        {
            return Result<LicenseStateDto>.Fail(
                "NO_TRUSTED_KEY",
                "Offline license verification public key is not configured in this build.");
        }

        string trimmed = token.Trim();
        string[] parts = trimmed.Split('.');
        if (parts.Length != 2)
        {
            return Result<LicenseStateDto>.Fail("INVALID_FORMAT", "License token must be '<base64url-payload>.<base64url-signature>'.");
        }

        byte[] payloadBytes;
        byte[] sigBytes;
        try
        {
            payloadBytes = DecodeBase64Url(parts[0]);
            sigBytes = DecodeBase64Url(parts[1]);
        }
        catch (FormatException)
        {
            return Result<LicenseStateDto>.Fail("INVALID_ENCODING", "License token contains invalid Base64Url encoding.");
        }

        try
        {
            using var ecdsa = ECDsa.Create();
            ecdsa.ImportFromPem(_trustedPublicKeyPem);
            bool valid = ecdsa.VerifyData(payloadBytes, sigBytes, HashAlgorithmName.SHA256);
            if (!valid)
            {
                return Result<LicenseStateDto>.Fail("INVALID_SIGNATURE", "License cryptographic signature is invalid.");
            }
        }
        catch (CryptographicException ex)
        {
            return Result<LicenseStateDto>.Fail("CRYPTO_ERROR", $"Public key or signature error: {ex.Message}");
        }

        LicensePayload? payload;
        try
        {
            payload = JsonSerializer.Deserialize<LicensePayload>(Encoding.UTF8.GetString(payloadBytes));
        }
        catch (JsonException)
        {
            return Result<LicenseStateDto>.Fail("INVALID_PAYLOAD", "License payload JSON is malformed.");
        }

        if (payload is null || string.IsNullOrWhiteSpace(payload.KeyId) || string.IsNullOrWhiteSpace(payload.Licensee))
        {
            return Result<LicenseStateDto>.Fail("INVALID_PAYLOAD", "License payload is missing required fields.");
        }

        if (payload.ExpiresAt.HasValue && payload.ExpiresAt.Value < DateTimeOffset.UtcNow)
        {
            return Result<LicenseStateDto>.Ok(new LicenseStateDto(
                LicenseStatus.Expired, payload.Licensee, payload.Edition, payload.KeyId, payload.ExpiresAt,
                $"License expired on {payload.ExpiresAt.Value:yyyy-MM-dd}."));
        }

        return Result<LicenseStateDto>.Ok(new LicenseStateDto(
            LicenseStatus.Activated, payload.Licensee, payload.Edition, payload.KeyId, payload.ExpiresAt,
            $"Valid signed license for {payload.Licensee}."));
    }

    private static byte[] DecodeBase64Url(string input)
    {
        string s = input.Replace('-', '+').Replace('_', '/');
        switch (s.Length % 4)
        {
            case 2: s += "=="; break;
            case 3: s += "="; break;
        }
        return Convert.FromBase64String(s);
    }

    public static string EncodeBase64Url(byte[] bytes) =>
        Convert.ToBase64String(bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_');
}
