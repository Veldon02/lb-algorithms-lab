using System.Diagnostics;
using Microsoft.AspNetCore.HttpOverrides;

var builder = WebApplication.CreateBuilder(args);

// Щоб коректно бачити клієнтський IP за HAProxy (X-Forwarded-For)
builder.Services.Configure<ForwardedHeadersOptions>(options =>
{
    options.ForwardedHeaders = ForwardedHeaders.XForwardedFor | ForwardedHeaders.XForwardedProto;
    // У dev можна дозволити все. У prod — краще обмежити KnownProxies/KnownNetworks.
    options.KnownNetworks.Clear();
    options.KnownProxies.Clear();
});

var app = builder.Build();
app.UseForwardedHeaders();

var instanceId = Environment.GetEnvironmentVariable("INSTANCE_ID")
                ?? $"inst-{Environment.MachineName}-{Guid.NewGuid():N}[..8]";

var delayProfile = ParseDelayProfile("DELAY_PROFILE_MS");
var hostname = Environment.MachineName;

// детермінований хеш hostname → індекс у профілі
var profileIndex = Math.Abs(hostname.GetHashCode()) % delayProfile.Length;
var baseDelayMs = delayProfile[profileIndex];

var jitterMs = ParseIntEnv("JITTER_MS", 0);
var errorRatePct = ParseIntEnv("ERROR_RATE_PCT", 0);

var rng = new Random();

app.MapGet("/", (HttpContext ctx) =>
{
    return Results.Json(new
    {
        message = "Backend instance is running",
        instanceId,
        nowUtc = DateTimeOffset.UtcNow,
        clientIp = ctx.Connection.RemoteIpAddress?.ToString()
    });
});

app.MapGet("/health", () =>
{
    // Для HAProxy HTTP health check
    return Results.Ok("OK");
});

app.MapGet("/info", (HttpContext ctx) =>
{
    return Results.Json(new
    {
        instanceId,
        baseDelayMs,
        jitterMs,
        errorRatePct,
        profileIndex,
        delayProfile,
        headers = new
        {
            xForwardedFor = ctx.Request.Headers["X-Forwarded-For"].ToString(),
            xForwardedProto = ctx.Request.Headers["X-Forwarded-Proto"].ToString()
        }
    });
});

app.MapGet("/work", async (HttpContext ctx, int? delayMs) =>
{
    // delayMs у query має пріоритет. Якщо його нема — беремо BASE_DELAY_MS + випадковий jitter.
    var effectiveDelay = delayMs ?? (baseDelayMs + (jitterMs > 0 ? rng.Next(0, jitterMs + 1) : 0));

    // Імітація помилок (для тестів реакції балансера/ретраїв/health)
    if (errorRatePct > 0 && rng.Next(0, 100) < errorRatePct)
    {
        return Results.Problem(
            title: "Simulated backend error",
            statusCode: StatusCodes.Status500InternalServerError,
            detail: $"Instance {instanceId} intentionally failed");
    }

    var sw = Stopwatch.StartNew();
    if (effectiveDelay > 0)
        await Task.Delay(effectiveDelay);

    sw.Stop();

    var response = new
    {
        instanceId,
        request = new
        {
            method = ctx.Request.Method,
            path = ctx.Request.Path.ToString(),
            queryString = ctx.Request.QueryString.ToString(),
            traceId = ctx.TraceIdentifier,
            clientIp = ctx.Connection.RemoteIpAddress?.ToString(),
            xForwardedFor = ctx.Request.Headers["X-Forwarded-For"].ToString()
        },
        timings = new
        {
            simulatedDelayMs = effectiveDelay,
            handlerElapsedMs = sw.Elapsed.TotalMilliseconds
        },
        nowUtc = DateTimeOffset.UtcNow
    };

    Console.WriteLine($"[{DateTimeOffset.UtcNow:O}] {instanceId} /work delay={effectiveDelay}ms " +
                      $"elapsed={sw.Elapsed.TotalMilliseconds:F2}ms ip={ctx.Connection.RemoteIpAddress}");

    return Results.Json(response);
});

app.Run();

static int ParseIntEnv(string name, int defaultValue)
{
    var v = Environment.GetEnvironmentVariable(name);
    return int.TryParse(v, out var n) ? n : defaultValue;
}

static int[] ParseDelayProfile(string envName)
{
    var raw = Environment.GetEnvironmentVariable(envName);

    if (string.IsNullOrWhiteSpace(raw))
        return new[] { 20 }; // fallback, якщо env не заданий

    return raw
        .Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
        .Select(v => int.TryParse(v, out var n) ? n : 0)
        .Where(n => n >= 0)
        .ToArray();
}
