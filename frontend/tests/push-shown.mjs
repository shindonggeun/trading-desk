// #1329 Read a pushed notification only after the product worker's own showNotification() settled.
// Chrome reconciles registration.getNotifications() with the notifications it displays and deletes a stored one it
// has not displayed yet. A read that overlaps showNotification() can therefore delete the notification being shown:
// it is gone right when showNotification() resolves, with no notificationclose. Under the tests' context.route
// interception a 10 ms getNotifications() poll lost about 1 push in 50 this way; without the overlapping read none.

/** Arm before delivering the push. The next showNotification() for `tag` in the worker stays the real call; only its
 *  promise is kept. In the worker, `await self.waitShownForTest()` then waits for it (at most `ms`, rejecting with the
 *  call's own error) and can be used once per arm, so a delivery without its own arm fails instead of racing. */
export async function armShown(worker, tag) {
  await worker.evaluate((tag) => {
    const registration = self.registration;
    delete registration.showNotification; // the prototype's method, even if an earlier arm was never used
    const show = registration.showNotification;
    const shown = new Promise((resolve, reject) => {
      registration.showNotification = function (title, options) {
        const call = show.call(this, title, options);
        if (options?.tag === tag) {
          delete registration.showNotification;
          call.then(resolve, reject);
        }
        return call;
      };
    });
    shown.catch(() => {}); // reported by waitShownForTest, not as an unhandled rejection
    self.waitShownForTest = async (ms = 10_000) => {
      self.waitShownForTest = async () => { throw new Error("armShown() before delivering another push"); };
      let timer;
      try {
        await Promise.race([shown, new Promise((_, reject) => {
          timer = setTimeout(() => reject(new Error(`The product worker did not show a notification for ${tag}`)), ms);
        })]);
      } finally {
        clearTimeout(timer);
      }
    };
  }, tag);
}
