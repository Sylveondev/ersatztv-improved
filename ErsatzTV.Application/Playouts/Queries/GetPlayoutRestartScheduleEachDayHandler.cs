using ErsatzTV.Infrastructure.Data;
using Microsoft.EntityFrameworkCore;

namespace ErsatzTV.Application.Playouts;

public class GetPlayoutRestartScheduleEachDayHandler(IDbContextFactory<TvContext> dbContextFactory)
    : IRequestHandler<GetPlayoutRestartScheduleEachDay, bool>
{
    public async Task<bool> Handle(GetPlayoutRestartScheduleEachDay request, CancellationToken cancellationToken)
    {
        await using TvContext dbContext = await dbContextFactory.CreateDbContextAsync(cancellationToken);
        return await dbContext.Playouts
            .AsNoTracking()
            .Where(p => p.Id == request.PlayoutId)
            .Select(p => p.RestartScheduleEachDay)
            .FirstOrDefaultAsync(cancellationToken);
    }
}
