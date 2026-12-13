// One-shot DSH profile overlay: list only registered model IDs, never send a prompt.
export const inject = ['llm', 'appReady', 'appExit']

export function apply(ctx) {
  const unsubscribe = ctx.appReady.onReady(() => {
    // Subscription plugins may register their routes asynchronously on startup.
    const timer = setTimeout(async () => {
      try {
        const entries = await Promise.all(ctx.llm.listProviders().map(async ({ id }) => {
          try {
            const models = await ctx.llm.listModels(id)
            return [id, models.map(model => model.id)]
          } catch {
            return [id, []]
          }
        }))
        process.stdout.write(`TB_DSH_CATALOG ${JSON.stringify(Object.fromEntries(entries))}\n`, () => ctx.appExit(0))
      } catch {
        ctx.appExit(1)
      }
    }, 2000)
    ctx.effect(() => () => clearTimeout(timer), 'tb model catalog timer')
  })
  ctx.effect(() => unsubscribe, 'tb model catalog readiness')
}
