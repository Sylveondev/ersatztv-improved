namespace ErsatzTV.Core.Domain.Filler;

public enum FillerKind
{
    None = 0,
    PreRoll = 1,
    MidRoll = 2,
    PostRoll = 3,
    Tail = 4,
    Fallback = 5,

    // ersatztv-improved: break bumpers around mid-roll and before post-roll
    MidRollIntro = 6,
    MidRollOutro = 7,
    PostRollIntro = 8,

    // ersatztv-improved: plays at the end of a program, before post-roll, to show what's on next
    Next = 9,

    GuideMode = 99,

    DecoDefault = 100
}
