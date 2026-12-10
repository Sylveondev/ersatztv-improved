namespace ErsatzTV.Application.Playouts;

public record GetPlayoutRestartScheduleEachDay(int PlayoutId) : IRequest<bool>;
