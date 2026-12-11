/* iBillboard legacy iOS client (armv7, iOS 4.0 - 10, jailbroken).
 *
 * A fullscreen UIWebView showing the host's display page, plus what a web
 * page cannot do on old iOS:
 *   - keep the screen on (idleTimerDisabled), whatever Auto-Lock is set to;
 *   - find hosts on the network via Bonjour (_ibillboard._tcp).
 *
 * Startup: search for a few seconds. One host found (or, failing that, the
 * last host used): count down 3 s with a Cancel button, then connect.
 * Several found: list them and let you pick. You can always type an address.
 * While connected, tap the screen for a "Hosts" back button (or hold two
 * fingers for 2 s) to disconnect and go back to the list.
 *
 * Manual retain/release throughout (no ARC on the oldest targets). */
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <sys/sysctl.h>
#include <signal.h>
#include <unistd.h>
#include <dlfcn.h>

/* WKWebView (iOS 8+) is used from iOS 13 on, where UIWebView no longer draws. It is only
 * reached at runtime, so the binary still loads on iOS 4; these are the calls we make. */
@protocol IBBWKWebView
- (id)initWithFrame:(CGRect)frame configuration:(id)configuration;
- (void)setNavigationDelegate:(id)delegate;
- (id)loadRequest:(NSURLRequest *)request;
- (id)loadHTMLString:(NSString *)html baseURL:(NSURL *)base;
- (void)stopLoading;
- (UIScrollView *)scrollView;
- (void)evaluateJavaScript:(NSString *)js completionHandler:(void (^)(id result, NSError *error))done;
@end
@protocol IBBWKConfiguration
- (void)setAllowsInlineMediaPlayback:(BOOL)yes;
- (void)setMediaTypesRequiringUserActionForPlayback:(NSUInteger)types;
@end

static NSString *const kHostKey = @"host";
static const NSTimeInterval kSearchTime = 3.0;
static const int kCountdown = 3;

@interface IBBViewController : UIViewController
@end

@implementation IBBViewController
/* The calibration photo, not the UI, accounts for how a device lies. */
- (BOOL)shouldAutorotateToInterfaceOrientation:(UIInterfaceOrientation)o {
    return o == UIInterfaceOrientationPortrait;
}
- (BOOL)shouldAutorotate { return NO; }
- (UIInterfaceOrientationMask)supportedInterfaceOrientations { return UIInterfaceOrientationMaskPortrait; }
- (BOOL)prefersStatusBarHidden { return YES; }
@end

@interface IBBAppDelegate : NSObject <UIApplicationDelegate, UIWebViewDelegate,
                                      NSNetServiceBrowserDelegate, NSNetServiceDelegate,
                                      UITextFieldDelegate, UIGestureRecognizerDelegate>
{
    UIWindow *window;
    IBBViewController *vc;
    UIView *web;               /* a UIWebView, or a WKWebView when wk */
    BOOL wk;
    UIView *setup;
    UILabel *msg;
    UIView *list;              /* one button per host found */
    UITextField *field;
    UIButton *go;
    UIButton *cancel;          /* stops the auto-connect countdown */
    UIButton *back;            /* over the display: back to the host list */
    NSNetServiceBrowser *browser;
    NSMutableArray *pending;   /* services being resolved (must be retained) */
    NSMutableArray *hosts;     /* NSDictionary: name, base */
    NSString *current;         /* base URL currently loaded, e.g. http://1.2.3.4:8080/ */
    BOOL loaded;
    BOOL autoConnect;          /* only until the user cancels, picks, or goes back */
    BOOL searched;             /* the initial search window has passed */
    NSTimer *readyTimer;       /* iOS 5 may never report the page finished loading */
    NSTimer *countdownTimer;
    int countdown;
    NSString *autoBase;
    NSString *autoName;
}
@end

@implementation IBBAppDelegate

- (void)keepAwake {
    [UIApplication sharedApplication].idleTimerDisabled = NO; /* toggling re-arms it */
    [UIApplication sharedApplication].idleTimerDisabled = YES;
}

- (BOOL)application:(UIApplication *)app didFinishLaunchingWithOptions:(NSDictionary *)opts {
    if ([app respondsToSelector:@selector(setStatusBarHidden:withAnimation:)])
        [app setStatusBarHidden:YES withAnimation:UIStatusBarAnimationNone];
    [self keepAwake];

    CGRect b = [[UIScreen mainScreen] bounds];
    window = [[UIWindow alloc] initWithFrame:b];
    window.backgroundColor = [UIColor blackColor];
    vc = [[IBBViewController alloc] init];
    vc.view.frame = b;
    vc.view.backgroundColor = [UIColor blackColor];

    Class wkClass = nil;
    if ([[[UIDevice currentDevice] systemVersion] floatValue] >= 13.0f) {
        dlopen("/System/Library/Frameworks/WebKit.framework/WebKit", RTLD_LAZY);
        wkClass = NSClassFromString(@"WKWebView");
    }
    UIScrollView *scroller = nil;
    if (wkClass) {
        wk = YES;
        id<IBBWKConfiguration> cfg = [[NSClassFromString(@"WKWebViewConfiguration") alloc] init];
        [cfg setAllowsInlineMediaPlayback:YES];             /* the wall's video plays in place */
        [cfg setMediaTypesRequiringUserActionForPlayback:0]; /* and without a tap */
        id<IBBWKWebView> w = [(id<IBBWKWebView>)[wkClass alloc] initWithFrame:vc.view.bounds configuration:cfg];
        [(id)cfg release];
        [w setNavigationDelegate:self];
        scroller = [w scrollView];
        web = (UIView *)w;
    } else {
        UIWebView *w = [[UIWebView alloc] initWithFrame:vc.view.bounds];
        w.scalesPageToFit = NO;
        w.delegate = self;
        /* play the wall's video in place, without a tap (both exist since iOS 4) */
        w.allowsInlineMediaPlayback = YES;
        w.mediaPlaybackRequiresUserAction = NO;
        for (UIView *v in w.subviews)      /* works on iOS 4 too, before UIWebView.scrollView */
            if ([v isKindOfClass:[UIScrollView class]]) scroller = (UIScrollView *)v;
        web = w;
    }
    web.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    web.backgroundColor = [UIColor blackColor];
    web.opaque = YES;
    scroller.bounces = NO;                 /* no rubber-banding */
    scroller.scrollEnabled = NO;
    [vc.view addSubview:web];

    back = [[UIButton buttonWithType:UIButtonTypeCustom] retain];
    back.frame = CGRectMake(10, 10, 96, 36);
    back.backgroundColor = [UIColor colorWithWhite:0.0 alpha:0.7];
    back.layer.cornerRadius = 8;
    back.titleLabel.font = [UIFont boldSystemFontOfSize:15];
    [back setTitle:@"‹ Hosts" forState:UIControlStateNormal];
    [back setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [back addTarget:self action:@selector(goBack) forControlEvents:UIControlEventTouchUpInside];
    back.hidden = YES;
    [vc.view addSubview:back];

    UITapGestureRecognizer *tap =
        [[UITapGestureRecognizer alloc] initWithTarget:self action:@selector(tapped:)];
    tap.cancelsTouchesInView = NO;
    tap.delegate = self;
    [web addGestureRecognizer:tap];
    [tap release];

    UILongPressGestureRecognizer *lp =
        [[UILongPressGestureRecognizer alloc] initWithTarget:self action:@selector(longPress:)];
    lp.numberOfTouchesRequired = 2;
    lp.minimumPressDuration = 2.0;
    lp.cancelsTouchesInView = NO;
    lp.delegate = self;
    [vc.view addGestureRecognizer:lp];
    [lp release];

    [self buildSetup];

    if ([window respondsToSelector:@selector(setRootViewController:)])
        window.rootViewController = vc;
    else
        [window addSubview:vc.view];
    [window makeKeyAndVisible];

    pending = [[NSMutableArray alloc] init];
    hosts = [[NSMutableArray alloc] init];
    autoConnect = YES;
    [self startSearch];
    [self performSelector:@selector(searchDone) withObject:nil afterDelay:kSearchTime];
    return YES;
}

- (void)applicationDidBecomeActive:(UIApplication *)app {
    [self keepAwake];
}

/* Tell the host straight away, so the admin page shows this device offline. */
- (void)applicationDidEnterBackground:(UIApplication *)app {
    if (loaded) [self runJS:@"window.ibbBye && window.ibbBye()"];
}

- (void)applicationWillEnterForeground:(UIApplication *)app {
    if (loaded) [self runJS:@"window.ibbBack && window.ibbBack()"];
}

- (BOOL)gestureRecognizer:(UIGestureRecognizer *)a shouldRecognizeSimultaneouslyWithGestureRecognizer:(UIGestureRecognizer *)b {
    return YES;
}

/* ---- setup screen ---- */

- (void)buildSetup {
    setup = [[UIView alloc] initWithFrame:vc.view.bounds];
    setup.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    setup.backgroundColor = [UIColor blackColor];

    UILabel *title = [[UILabel alloc] init];
    title.tag = 1;
    title.text = @"iBillboard";
    title.font = [UIFont boldSystemFontOfSize:28];
    title.textColor = [UIColor whiteColor];
    title.backgroundColor = [UIColor clearColor];
    title.textAlignment = NSTextAlignmentCenter;
    [setup addSubview:title];
    [title release];

    msg = [[UILabel alloc] init];
    msg.numberOfLines = 3;
    msg.font = [UIFont systemFontOfSize:15];
    msg.textColor = [UIColor lightGrayColor];
    msg.backgroundColor = [UIColor clearColor];
    msg.textAlignment = NSTextAlignmentCenter;
    msg.text = @"Looking for hosts on this Wi-Fi…";
    [setup addSubview:msg];

    cancel = [[UIButton buttonWithType:UIButtonTypeRoundedRect] retain];
    [cancel setTitle:@"Cancel" forState:UIControlStateNormal];
    [cancel addTarget:self action:@selector(cancelAuto) forControlEvents:UIControlEventTouchUpInside];
    cancel.hidden = YES;
    [setup addSubview:cancel];

    list = [[UIView alloc] init];
    list.backgroundColor = [UIColor clearColor];
    [setup addSubview:list];

    field = [[UITextField alloc] init];
    field.borderStyle = UITextBorderStyleRoundedRect;
    field.placeholder = @"or type an address, e.g. 192.168.1.20:8080";
    field.font = [UIFont systemFontOfSize:15];
    field.keyboardType = UIKeyboardTypeURL;
    field.autocapitalizationType = UITextAutocapitalizationTypeNone;
    field.autocorrectionType = UITextAutocorrectionTypeNo;
    field.returnKeyType = UIReturnKeyGo;
    field.clearButtonMode = UITextFieldViewModeWhileEditing;
    field.delegate = self;
    field.text = [[NSUserDefaults standardUserDefaults] stringForKey:kHostKey];
    [setup addSubview:field];

    go = [[UIButton buttonWithType:UIButtonTypeRoundedRect] retain];
    [go setTitle:@"Connect" forState:UIControlStateNormal];
    [go addTarget:self action:@selector(connectTyped) forControlEvents:UIControlEventTouchUpInside];
    [setup addSubview:go];

    [vc.view addSubview:setup];
    [self layoutSetup];
}

- (void)layoutSetup {
    CGRect b = vc.view.bounds;
    CGFloat w = MIN(b.size.width - 40, 400), x = (b.size.width - w) / 2, y = b.size.height * 0.12;
    [setup viewWithTag:1].frame = CGRectMake(x, y, w, 36);
    y += 44;
    msg.frame = CGRectMake(x, y, w, 60);
    y += 66;
    if (!cancel.hidden) {
        cancel.frame = CGRectMake(x + (w - 120) / 2, y, 120, 40);
        y += 52;
    }
    CGFloat ly = 0;
    for (UIView *v in list.subviews) {
        v.frame = CGRectMake(0, ly, w, 44);
        ly += 52;
    }
    list.frame = CGRectMake(x, y, w, ly);
    y += ly + (ly > 0 ? 8 : 0);
    field.frame = CGRectMake(x, y, w, 36);
    y += 48;
    go.frame = CGRectMake(x + (w - 120) / 2, y, 120, 40);
}

- (void)rebuildList {
    for (UIView *v in [[list.subviews copy] autorelease]) [v removeFromSuperview];
    NSUInteger i = 0;
    for (NSDictionary *h in hosts) {
        UIButton *btn = [UIButton buttonWithType:UIButtonTypeRoundedRect];
        btn.tag = (NSInteger)i++;
        btn.titleLabel.font = [UIFont boldSystemFontOfSize:16];
        [btn setTitle:[h objectForKey:@"name"] forState:UIControlStateNormal];
        [btn addTarget:self action:@selector(pickHost:) forControlEvents:UIControlEventTouchUpInside];
        [list addSubview:btn];
    }
    [self layoutSetup];
}

- (void)showSetup:(NSString *)text {
    msg.text = text;
    setup.hidden = NO;
    back.hidden = YES;
    [vc.view bringSubviewToFront:setup];
    [self layoutSetup];
}

- (void)setCancelShown:(BOOL)shown {
    cancel.hidden = !shown;
    [self layoutSetup];
}

/* ---- back button over the display ---- */

- (void)tapped:(UIGestureRecognizer *)g {
    if (!setup.hidden) return;
    back.hidden = NO;
    [vc.view bringSubviewToFront:back];
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(hideBack) object:nil];
    [self performSelector:@selector(hideBack) withObject:nil afterDelay:4.0];
}

- (void)hideBack {
    back.hidden = YES;
}

- (void)longPress:(UIGestureRecognizer *)g {
    if (g.state == UIGestureRecognizerStateBegan && setup.hidden) [self goBack];
}

- (void)goBack {
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(hideBack) object:nil];
    if (loaded) [self runJS:@"window.ibbBye && window.ibbBye()"];
    [self disconnect];
    autoConnect = NO;
    [self showSetup:@"Disconnected. Pick a host, or type an address."];
    [self startSearch];
}

- (void)disconnect {
    [readyTimer invalidate];
    readyTimer = nil;
    [current release];
    current = nil;
    loaded = NO;
    [(id)web stopLoading];
    [(id<IBBWKWebView>)web loadHTMLString:@"<html><body style='background:#000'></body></html>" baseURL:nil];
}

/* ---- auto-connect, with a way out ---- */

- (void)searchDone {
    searched = YES;
    [self decide];
}

- (void)decide {
    if (!autoConnect || current || countdownTimer) return;
    if ([hosts count] == 1) {
        NSDictionary *h = [hosts objectAtIndex:0];
        [self startCountdown:[h objectForKey:@"base"] name:[h objectForKey:@"name"]];
    } else if ([hosts count] > 1) {
        msg.text = [NSString stringWithFormat:@"Found %lu hosts. Pick one.", (unsigned long)[hosts count]];
    } else {
        NSString *saved = [[NSUserDefaults standardUserDefaults] stringForKey:kHostKey];
        if ([saved length])
            [self startCountdown:[NSString stringWithFormat:@"http://%@/", saved] name:saved];
        else
            msg.text = @"No host found yet. Is the host running on this Wi-Fi? You can also type its address.";
    }
}

- (void)startCountdown:(NSString *)base name:(NSString *)name {
    [autoBase release];
    autoBase = [base copy];
    [autoName release];
    autoName = [name copy];
    countdown = kCountdown;
    [self setCancelShown:YES];
    [self updateCountdown];
    countdownTimer = [NSTimer scheduledTimerWithTimeInterval:1.0 target:self
                                                    selector:@selector(tick) userInfo:nil repeats:YES];
}

- (void)updateCountdown {
    msg.text = [NSString stringWithFormat:@"Connecting to %@ in %d…", autoName, countdown];
}

- (void)tick {
    if (--countdown > 0) { [self updateCountdown]; return; }
    [self stopCountdown];
    [self load:autoBase];
}

- (void)stopCountdown {
    [countdownTimer invalidate];
    countdownTimer = nil;
    [self setCancelShown:NO];
}

- (void)cancelAuto {
    [self stopCountdown];
    autoConnect = NO;
    msg.text = @"Auto-connect cancelled. Pick a host, or type an address.";
}

- (void)pickHost:(UIButton *)btn {
    if (btn.tag < 0 || (NSUInteger)btn.tag >= [hosts count]) return;
    [self stopCountdown];
    autoConnect = NO;
    [self load:[[hosts objectAtIndex:(NSUInteger)btn.tag] objectForKey:@"base"]];
}

- (BOOL)textFieldShouldReturn:(UITextField *)tf {
    [self connectTyped];
    return NO;
}

- (void)connectTyped {
    NSString *t = [field.text stringByTrimmingCharactersInSet:
                   [NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if ([t length] == 0) return;
    [field resignFirstResponder];
    [self stopCountdown];
    autoConnect = NO;
    if ([t rangeOfString:@"://"].location == NSNotFound)
        t = [@"http://" stringByAppendingString:t];
    if ([t rangeOfString:@":" options:0 range:NSMakeRange(7, [t length] - 7)].location == NSNotFound)
        t = [t stringByAppendingString:@":8080"];  /* default host port */
    if (![t hasSuffix:@"/"]) t = [t stringByAppendingString:@"/"];
    [self load:t];
}

/* ---- loading the display page ---- */

- (void)load:(NSString *)base {
    [current release];
    current = [base copy];
    loaded = NO;
    msg.text = [NSString stringWithFormat:@"Connecting to %@…", base];
    /* tell the page it's in the app: it can play video inline, maybe set the
       backlight (iOS 5+), and which model this is (for brightness matching) */
    char machine[64] = "";
    size_t len = sizeof(machine) - 1;
    sysctlbyname("hw.machine", machine, &len, NULL, 0);
    BOOL bl = [[UIScreen mainScreen] respondsToSelector:@selector(setBrightness:)];
    NSString *q = [NSString stringWithFormat:@"?native=1&bl=%d&model=%s", bl ? 1 : 0, machine];
    NSURL *u = [NSURL URLWithString:[base stringByAppendingString:q]];
    NSURLRequest *r = [NSURLRequest requestWithURL:u
                                       cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                   timeoutInterval:10];
    [(id<IBBWKWebView>)web loadRequest:r];
    [readyTimer invalidate];
    readyTimer = [NSTimer scheduledTimerWithTimeInterval:0.5 target:self
                                                selector:@selector(checkReady) userInfo:nil repeats:YES];
}

- (void)runJS:(NSString *)js {
    if (wk) [(id<IBBWKWebView>)web evaluateJavaScript:js completionHandler:nil];
    else [(UIWebView *)web stringByEvaluatingJavaScriptFromString:js];
}

/* The display page keeps a long-poll request open; on iOS 5 that can stop
 * webViewDidFinishLoad from ever firing, so also ask the page directly. */
- (void)checkReady {
    if (loaded || !current) { [readyTimer invalidate]; readyTimer = nil; return; }
    NSString *js = @"(document.readyState != 'loading' && document.getElementById('s')) ? '1' : ''";
    if (wk) {
        [(id<IBBWKWebView>)web evaluateJavaScript:js completionHandler:^(id result, NSError *error) {
            if ([result isKindOfClass:[NSString class]] && [result isEqualToString:@"1"]) [self pageReady];
        }];
    } else if ([[(UIWebView *)web stringByEvaluatingJavaScriptFromString:js] isEqualToString:@"1"]) {
        [self pageReady];
    }
}

- (void)handleAppURL:(NSURL *)u {
    if ([[u host] isEqualToString:@"brightness"]) {
        NSString *query = [u query];
        NSRange eq = [query rangeOfString:@"v="];
        UIScreen *screen = [UIScreen mainScreen];
        if (eq.location != NSNotFound && [screen respondsToSelector:@selector(setBrightness:)]) {
            float v = [[query substringFromIndex:eq.location + 2] floatValue];
            if (v < 0.02f) v = 0.02f;
            if (v > 1.0f) v = 1.0f;
            [screen setBrightness:v];
        }
    }
}

/* WKWebView's navigation delegate */
- (void)webView:(id)w decidePolicyForNavigationAction:(id)action decisionHandler:(void (^)(NSInteger))decide {
    NSURL *u = [[action request] URL];
    if ([[u scheme] isEqualToString:@"ibb"]) { [self handleAppURL:u]; decide(0); }  /* cancel */
    else decide(1);                                                                   /* allow */
}
- (void)webView:(id)w didFinishNavigation:(id)nav { [self checkReady]; }
- (void)webView:(id)w didFailNavigation:(id)nav withError:(NSError *)e { [self loadFailed:e]; }
- (void)webView:(id)w didFailProvisionalNavigation:(id)nav withError:(NSError *)e { [self loadFailed:e]; }

/* The page asks for things only the app can do by loading ibb:// URLs (in a hidden iframe). */
/* The page asks for things only the app can do by loading ibb:// URLs (in a hidden iframe). */
- (BOOL)webView:(UIWebView *)w shouldStartLoadWithRequest:(NSURLRequest *)r navigationType:(UIWebViewNavigationType)t {
    if (![[[r URL] scheme] isEqualToString:@"ibb"]) return YES;
    [self handleAppURL:[r URL]];
    return NO;
}

- (void)webViewDidFinishLoad:(UIWebView *)w { [self checkReady]; }

/* The display page is up (not the blank page from disconnect). */
- (void)pageReady {
    if (loaded || !current) return;
    loaded = YES;
    [readyTimer invalidate];
    readyTimer = nil;
    NSString *hp = [[current stringByReplacingOccurrencesOfString:@"http://" withString:@""]
                    stringByTrimmingCharactersInSet:[NSCharacterSet characterSetWithCharactersInString:@"/"]];
    [[NSUserDefaults standardUserDefaults] setObject:hp forKey:kHostKey];
    [[NSUserDefaults standardUserDefaults] synchronize];
    field.text = hp;
    [field resignFirstResponder];
    [browser stop];
    setup.hidden = YES;
}

- (void)webView:(UIWebView *)w didFailLoadWithError:(NSError *)e { [self loadFailed:e]; }

- (void)loadFailed:(NSError *)e {
    if ([e code] == NSURLErrorCancelled || !current) return;
    NSString *was = [[current retain] autorelease];
    [self disconnect];
    [self showSetup:[NSString stringWithFormat:@"Couldn't reach %@. Pick a host, or type an address.", was]];
    [self startSearch];
}

/* ---- Bonjour ---- */

- (void)startSearch {
    [browser stop];
    [browser release];
    [hosts removeAllObjects];
    [self rebuildList];
    browser = [[NSNetServiceBrowser alloc] init];
    browser.delegate = self;
    [browser searchForServicesOfType:@"_ibillboard._tcp." inDomain:@"local."];
}

- (void)netServiceBrowser:(NSNetServiceBrowser *)b didFindService:(NSNetService *)s moreComing:(BOOL)more {
    [pending addObject:s];
    s.delegate = self;
    [s resolveWithTimeout:5.0];
}

- (void)netServiceBrowser:(NSNetServiceBrowser *)b didRemoveService:(NSNetService *)s moreComing:(BOOL)more {
    NSString *name = [self displayName:s];
    for (NSUInteger i = 0; i < [hosts count]; i++) {
        if ([[[hosts objectAtIndex:i] objectForKey:@"name"] isEqualToString:name]) {
            [hosts removeObjectAtIndex:i];
            break;
        }
    }
    [self rebuildList];
}

- (NSString *)displayName:(NSNetService *)s {
    NSString *n = [s name];
    if ([n hasPrefix:@"iBillboard on "]) n = [n substringFromIndex:14];
    return n;
}

- (void)netServiceDidResolveAddress:(NSNetService *)s {
    for (NSData *d in [s addresses]) {
        const struct sockaddr *sa = (const struct sockaddr *)[d bytes];
        if ([d length] < sizeof(struct sockaddr_in) || sa->sa_family != AF_INET) continue;
        const struct sockaddr_in *in4 = (const struct sockaddr_in *)sa;
        char ip[INET_ADDRSTRLEN];
        if (!inet_ntop(AF_INET, &in4->sin_addr, ip, sizeof ip)) continue;
        NSString *base = [NSString stringWithFormat:@"http://%s:%d/", ip, (int)ntohs(in4->sin_port)];
        NSString *name = [self displayName:s];
        BOOL known = NO;
        for (NSDictionary *h in hosts)
            if ([[h objectForKey:@"name"] isEqualToString:name]) known = YES;
        if (!known) {
            [hosts addObject:[NSDictionary dictionaryWithObjectsAndKeys:name, @"name", base, @"base", nil]];
            [self rebuildList];
            if (countdownTimer && [hosts count] > 1) {   /* a second host showed up: let the user choose */
                [self stopCountdown];
                msg.text = [NSString stringWithFormat:@"Found %lu hosts. Pick one.", (unsigned long)[hosts count]];
            } else if (searched) {
                [self decide];
            }
        }
        break;
    }
    [s stop];
    [pending removeObject:s];
}

- (void)netService:(NSNetService *)s didNotResolve:(NSDictionary *)err {
    [pending removeObject:s];
}

@end

/* An older copy of this app that is still alive (for example suspended in the background
 * while Cydia installed an update) keeps the app's name registered with launchd, and every
 * new launch then aborts inside UIApplicationMain. Close any such copy first. */
static int sameName(const char *a, const char *b) {  /* the armv7 SDK stubs lack strcmp */
    while (*a && *a == *b) { a++; b++; }
    return *a == *b;
}

static void closeStaleCopies(void) {
    int mib[3] = { CTL_KERN, KERN_PROC, KERN_PROC_ALL };
    size_t size = 0;
    if (sysctl(mib, 3, NULL, &size, NULL, 0) != 0 || size == 0) return;
    size += size / 4;
    struct kinfo_proc *procs = malloc(size);
    if (!procs) return;
    if (sysctl(mib, 3, procs, &size, NULL, 0) != 0) { free(procs); return; }
    pid_t me = getpid(), stale[16];
    int n = 0;
    for (size_t i = 0; i < size / sizeof(struct kinfo_proc) && n < 16; i++) {
        struct kinfo_proc *p = &procs[i];
        if (p->kp_proc.p_pid != me && p->kp_eproc.e_ucred.cr_uid == getuid()
                && sameName(p->kp_proc.p_comm, "iBillboard"))
            stale[n++] = p->kp_proc.p_pid;
    }
    free(procs);
    for (int i = 0; i < n; i++) kill(stale[i], SIGKILL);
    for (int tries = 0; n && tries < 40; tries++) {  /* wait up to 2 s for them to go */
        int alive = 0;
        for (int i = 0; i < n; i++) if (kill(stale[i], 0) == 0) alive++;
        if (!alive) break;
        usleep(50000);
    }
    if (n) usleep(300000);  /* let launchd release the name */
}

int main(int argc, char *argv[]) {
    closeStaleCopies();
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    int r = UIApplicationMain(argc, argv, nil, @"IBBAppDelegate");
    [pool release];
    return r;
}
