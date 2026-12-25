namespace PartitionDataRecovery.SharedModels;

public enum NativeStatus
{
    Ok = 0,
    InvalidArg = 1,
    NotFound = 2,
    AccessDenied = 3,
    IoError = 4,
    DeviceDisconnected = 5,
    Unsupported = 6,
    OutOfRange = 7,
    Overflow = 8,
    CorruptMetadata = 9,
    BufferTooSmall = 10,
    InternalError = 11,
    Cancelled = 12
}

public enum MediaType
{
    Unknown = 0,
    Hdd = 1,
    Ssd = 2,
    Nvme = 3,
    Usb = 4,
    DiskImage = 5
}

public enum FilesystemType
{
    Unknown = 0,
    Ntfs = 1,
    Fat16 = 2,
    Fat32 = 3,
    ExFat = 4,
    BitLocker = 5
}

public enum PartitionScheme
{
    Unknown = 0,
    Raw = 1,
    Mbr = 2,
    Gpt = 3,
    GptBackup = 4
}

public enum ScanMode
{
    Quick = 0,
    Deep = 1,
    LostPartition = 2,
    RawSignature = 3
}

public enum FileCategory
{
    All = 0,
    Images = 1,
    Videos = 2,
    Audio = 3,
    Documents = 4,
    Archives = 5,
    Databases = 6,
    Executables = 7,
    Other = 8
}

public enum RecoveryMethod
{
    FilesystemMetadata = 0,
    DirectoryIndex = 1,
    RawSignatureCarve = 2
}

public enum RecoveryIntegrityStatus
{
    Unknown = 0,
    Verified = 1,
    Partial = 2,
    TrimZeroed = 3,
    Corrupt = 4,
    Failed = 5
}

public enum LicenseStatus
{
    Unlicensed = 0,
    Trial = 1,
    Activated = 2,
    Expired = 3,
    InvalidSignature = 4
}
