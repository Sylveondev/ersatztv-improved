using ErsatzTV.Core;

namespace ErsatzTV.Application.Playouts;

public record ReplacePlayoutAlternateScheduleItems(
    int PlayoutId,
    List<ReplacePlayoutAlternateSchedule> Items,
    bool? RestartScheduleEachDay = null)
    : IRequest<Either<BaseError, Unit>>;
