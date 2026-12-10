/* iBillboard legacy iOS client (armv7, iOS 4.0 - 10, jailbroken).
 *
 * A fullscreen UIWebView showing the host's display page, plus the two things
 * a web page cannot do on old iOS:
 *   - keep the screen on (idleTimerDisabled), whatever Auto-Lock is set to;
 *   - find the host by itself, via Bonjour (_ibillboard._tcp).
 * If Bonjour finds nothing, it falls back to the last host used, and a setup
 * screen lets you type one in. Two-finger long press reopens that screen.
 *
 * Manual retain/release throughout (no ARC on the oldest targets). */
#import <UIKit/UIKit.h>
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>

static NSString *const kHostKey = @"host";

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
                                      UITextFieldDelegate>
{
    UIWindow *window;
    IBBViewController *vc;
    UIWebView *web;
    UIView *setup;
    UILabel *msg;
    UITextField *field;
    NSNetServiceBrowser *browser;
    NSMutableArray *pending;   /* services being resolved (must be retained) */
    NSString *current;         /* base URL currently loaded, e.g. http://1.2.3.4:8080/ */
    BOOL loaded;
    NSTimer *readyTimer;       /* iOS 5 may never report the page finished loading */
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

    web = [[UIWebView alloc] initWithFrame:vc.view.bounds];
    web.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    web.backgroundColor = [UIColor blackColor];
    web.opaque = YES;
    web.scalesPageToFit = NO;
    web.delegate = self;
    for (UIView *v in web.subviews) {      /* no rubber-banding; works on iOS 4 too */
        if ([v isKindOfClass:[UIScrollView class]]) {
            ((UIScrollView *)v).bounces = NO;
            ((UIScrollView *)v).scrollEnabled = NO;
        }
    }
    [vc.view addSubview:web];

    [self buildSetup];

    UILongPressGestureRecognizer *lp =
        [[UILongPressGestureRecognizer alloc] initWithTarget:self action:@selector(longPress:)];
    lp.numberOfTouchesRequired = 2;
    lp.minimumPressDuration = 2.0;
    lp.cancelsTouchesInView = NO;
    [vc.view addGestureRecognizer:lp];
    [lp release];

    if ([window respondsToSelector:@selector(setRootViewController:)])
        window.rootViewController = vc;
    else
        [window addSubview:vc.view];
    [window makeKeyAndVisible];

    pending = [[NSMutableArray alloc] init];
    [self startSearch];
    /* If Bonjour is quiet, fall back to the last host that worked. */
    [self performSelector:@selector(fallback) withObject:nil afterDelay:4.0];
    return YES;
}

- (void)applicationDidBecomeActive:(UIApplication *)app {
    [self keepAwake];
}

/* ---- setup screen ---- */

- (void)buildSetup {
    CGRect b = vc.view.bounds;
    setup = [[UIView alloc] initWithFrame:b];
    setup.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    setup.backgroundColor = [UIColor blackColor];

    CGFloat w = MIN(b.size.width - 40, 400), x = (b.size.width - w) / 2, y = b.size.height * 0.22;

    UILabel *title = [[UILabel alloc] initWithFrame:CGRectMake(x, y, w, 36)];
    title.text = @"iBillboard";
    title.font = [UIFont boldSystemFontOfSize:28];
    title.textColor = [UIColor whiteColor];
    title.backgroundColor = [UIColor clearColor];
    title.textAlignment = NSTextAlignmentCenter;
    [setup addSubview:title];
    [title release];

    msg = [[UILabel alloc] initWithFrame:CGRectMake(x, y + 44, w, 60)];
    msg.numberOfLines = 3;
    msg.font = [UIFont systemFontOfSize:15];
    msg.textColor = [UIColor lightGrayColor];
    msg.backgroundColor = [UIColor clearColor];
    msg.textAlignment = NSTextAlignmentCenter;
    msg.text = @"Looking for the host on this Wi-Fi…";
    [setup addSubview:msg];

    field = [[UITextField alloc] initWithFrame:CGRectMake(x, y + 116, w, 36)];
    field.borderStyle = UITextBorderStyleRoundedRect;
    field.placeholder = @"or type host address, e.g. 192.168.1.20:8080";
    field.font = [UIFont systemFontOfSize:15];
    field.keyboardType = UIKeyboardTypeURL;
    field.autocapitalizationType = UITextAutocapitalizationTypeNone;
    field.autocorrectionType = UITextAutocorrectionTypeNo;
    field.returnKeyType = UIReturnKeyGo;
    field.clearButtonMode = UITextFieldViewModeWhileEditing;
    field.delegate = self;
    field.text = [[NSUserDefaults standardUserDefaults] stringForKey:kHostKey];
    [setup addSubview:field];

    UIButton *go = [UIButton buttonWithType:UIButtonTypeRoundedRect];
    go.frame = CGRectMake(x + (w - 120) / 2, y + 166, 120, 40);
    [go setTitle:@"Connect" forState:UIControlStateNormal];
    [go addTarget:self action:@selector(connectTyped) forControlEvents:UIControlEventTouchUpInside];
    [setup addSubview:go];

    [vc.view addSubview:setup];
}

- (void)showSetup:(NSString *)text {
    msg.text = text;
    setup.hidden = NO;
    [vc.view bringSubviewToFront:setup];
}

- (void)longPress:(UIGestureRecognizer *)g {
    if (g.state != UIGestureRecognizerStateBegan) return;
    [self showSetup:@"Connected to the host below. Type another address to switch."];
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
    if ([t rangeOfString:@"://"].location == NSNotFound)
        t = [@"http://" stringByAppendingString:t];
    if ([t rangeOfString:@":" options:0 range:NSMakeRange(7, [t length] - 7)].location == NSNotFound)
        t = [t stringByAppendingString:@":8080"];  /* default host port */
    if (![t hasSuffix:@"/"]) t = [t stringByAppendingString:@"/"];
    [self load:t];
}

/* ---- loading the display page ---- */

- (void)load:(NSString *)base {
    [NSObject cancelPreviousPerformRequestsWithTarget:self selector:@selector(fallback) object:nil];
    [current release];
    current = [base copy];
    loaded = NO;
    msg.text = [NSString stringWithFormat:@"Connecting to %@…", base];
    NSURLRequest *r = [NSURLRequest requestWithURL:[NSURL URLWithString:base]
                                       cachePolicy:NSURLRequestReloadIgnoringLocalCacheData
                                   timeoutInterval:10];
    [web loadRequest:r];
    [readyTimer invalidate];
    readyTimer = [NSTimer scheduledTimerWithTimeInterval:0.5 target:self
                                                selector:@selector(checkReady) userInfo:nil repeats:YES];
}

/* The display page keeps a long-poll request open; on iOS 5 that can stop
 * webViewDidFinishLoad from ever firing, so also ask the page directly. */
- (void)checkReady {
    if (loaded || !current) { [readyTimer invalidate]; readyTimer = nil; return; }
    NSString *ok = [web stringByEvaluatingJavaScriptFromString:
        @"(document.readyState != 'loading' && document.getElementById('s')) ? '1' : ''"];
    if ([ok isEqualToString:@"1"]) [self webViewDidFinishLoad:web];
}

- (void)webViewDidFinishLoad:(UIWebView *)w {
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
    setup.hidden = YES;
}

- (void)webView:(UIWebView *)w didFailLoadWithError:(NSError *)e {
    if ([e code] == NSURLErrorCancelled) return;
    [self showSetup:[NSString stringWithFormat:@"Couldn't reach %@. Still looking…", current ?: @"the host"]];
    [current release];
    current = nil;
    [self performSelector:@selector(retry) withObject:nil afterDelay:3.0];
}

- (void)retry {
    if (current) return;     /* something else already connected */
    [self startSearch];
    [self performSelector:@selector(fallback) withObject:nil afterDelay:4.0];
}

- (void)fallback {
    if (current) return;
    NSString *h = [[NSUserDefaults standardUserDefaults] stringForKey:kHostKey];
    if ([h length]) [self load:[NSString stringWithFormat:@"http://%@/", h]];
    else msg.text = @"No host found yet. Is the host running on this Wi-Fi? You can also type its address.";
}

/* ---- Bonjour ---- */

- (void)startSearch {
    [browser stop];
    [browser release];
    browser = [[NSNetServiceBrowser alloc] init];
    browser.delegate = self;
    [browser searchForServicesOfType:@"_ibillboard._tcp." inDomain:@"local."];
}

- (void)netServiceBrowser:(NSNetServiceBrowser *)b didFindService:(NSNetService *)s moreComing:(BOOL)more {
    [pending addObject:s];
    s.delegate = self;
    [s resolveWithTimeout:5.0];
}

- (void)netServiceDidResolveAddress:(NSNetService *)s {
    for (NSData *d in [s addresses]) {
        const struct sockaddr *sa = (const struct sockaddr *)[d bytes];
        if ([d length] < sizeof(struct sockaddr_in) || sa->sa_family != AF_INET) continue;
        const struct sockaddr_in *in4 = (const struct sockaddr_in *)sa;
        char ip[INET_ADDRSTRLEN];
        if (!inet_ntop(AF_INET, &in4->sin_addr, ip, sizeof ip)) continue;
        NSString *base = [NSString stringWithFormat:@"http://%s:%d/", ip, (int)ntohs(in4->sin_port)];
        if (!(current && [current isEqualToString:base])) [self load:base];
        break;
    }
    [s stop];
    [pending removeObject:s];
}

- (void)netService:(NSNetService *)s didNotResolve:(NSDictionary *)err {
    [pending removeObject:s];
}

@end

int main(int argc, char *argv[]) {
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    int r = UIApplicationMain(argc, argv, nil, @"IBBAppDelegate");
    [pool release];
    return r;
}
