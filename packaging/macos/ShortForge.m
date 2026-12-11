// Finder and Launch Services deliver URL openings as Apple events. Keep this
// entry point native, while delegating engine lifecycle to the common desktop app.
#if __has_include(<AppKit/AppKit.h>)
#import <AppKit/AppKit.h>
#import <stdlib.h>
#import <string.h>
#else
#import "toolchain/CocoaInterfaces.h"
#endif

static BOOL runDesktop(NSString *action, BOOL wait) {
    NSBundle *bundle = [NSBundle mainBundle];
    NSString *python = [[bundle bundlePath] stringByAppendingPathComponent:@"Contents/Frameworks/PythonRuntime/bin/python3.15"];
    NSURL *appRoot = [[bundle resourceURL] URLByAppendingPathComponent:@"shortforge"];
    setenv("SHORTFORGE_DESKTOP_EXECUTABLE", [[bundle executablePath] fileSystemRepresentation], 1);
    setenv("PYTHONDONTWRITEBYTECODE", "1", 1);
    setenv("PYTHONNOUSERSITE", "1", 1);
    setenv("PYTHONSAFEPATH", "1", 1);
    NSTask *task = [NSTask new];
    [task setExecutableURL:[NSURL fileURLWithPath:python]];
    [task setCurrentDirectoryURL:appRoot];
    [task setArguments:[NSArray arrayWithObjects:@"-I", @"-B", @"-m", @"engine.desktop", action, nil]];
    NSError *error = nil;
    if (![task launchAndReturnError:&error]) {
        if (![action isEqualToString:@"--background"]) {
            NSAlert *alert = [NSAlert new];
            [alert setMessageText:@"ShortForge could not start"];
            [alert setInformativeText:[error localizedDescription]];
            [alert runModal];
        }
        return NO;
    }
    if (!wait) return YES;
    [task waitUntilExit];
    return [task terminationStatus] == 0;
}

@interface ShortForgeDelegate : NSObject <NSApplicationDelegate>
@property(nonatomic) BOOL handledLaunch;
@end

@implementation ShortForgeDelegate
- (void)openLibrary:(id)sender { runDesktop(nil, NO); }
- (void)chooseLibrary:(id)sender { runDesktop(@"--choose-library", NO); }
- (void)defaultLibrary:(id)sender { runDesktop(@"--default-library", NO); }
- (NSMenu *)actions {
    NSMenu *menu = [[NSMenu alloc] initWithTitle:@"ShortForge"];
    NSMenuItem *library = [menu addItemWithTitle:@"Open Library" action:@selector(openLibrary:) keyEquivalent:@"o"];
    [library setTarget:self];
    NSMenuItem *previous = [menu addItemWithTitle:@"Open a Previous Library…" action:@selector(chooseLibrary:) keyEquivalent:@""];
    [previous setTarget:self];
    NSMenuItem *standard = [menu addItemWithTitle:@"Use Default Library" action:@selector(defaultLibrary:) keyEquivalent:@""];
    [standard setTarget:self];
    return menu;
}
- (NSMenu *)applicationDockMenu:(NSApplication *)application { return [self actions]; }
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    NSMenu *main = [[NSMenu alloc] initWithTitle:@""];
    NSMenuItem *item = [main addItemWithTitle:@"ShortForge" action:NULL keyEquivalent:@""];
    NSMenu *app = [self actions];
    [app addItem:[NSMenuItem separatorItem]];
    [app addItemWithTitle:@"Quit ShortForge" action:@selector(terminate:) keyEquivalent:@"q"];
    [item setSubmenu:app];
    [[NSApplication sharedApplication] setMainMenu:main];
    [self performSelector:@selector(defaultLaunch) withObject:nil afterDelay:0.25];
}
- (void)defaultLaunch {
    if (!self.handledLaunch) [self openLibrary:nil];
    self.handledLaunch = YES;
}
- (void)application:(NSApplication *)app openURLs:(NSArray<NSURL *> *)urls {
    self.handledLaunch = YES;
    if ([urls count] == 1) {
        NSString *url = [[urls objectAtIndex:0] absoluteString];
        if ([url isEqualToString:@"shortforge://library"] || [url isEqualToString:@"shortforge://library/"]) {
            runDesktop(@"shortforge://library", NO);
            return;
        }
    }
    NSAlert *alert = [NSAlert new];
    [alert setMessageText:@"This link could not open ShortForge"];
    [alert setInformativeText:@"Open ShortForge from Applications to see your library."];
    [alert runModal];
}
- (BOOL)applicationShouldHandleReopen:(NSApplication *)app hasVisibleWindows:(BOOL)visible {
    self.handledLaunch = YES;
    [self openLibrary:nil];
    return YES;
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc > 1 && strncmp(argv[1], "-psn_", 5) != 0) {
            if (argc != 2) return 2;
            NSString *arg = [NSString stringWithUTF8String:argv[1]];
            if (![arg isEqualToString:@"--background"] && ![arg isEqualToString:@"--choose-library"] &&
                ![arg isEqualToString:@"--default-library"] && ![arg isEqualToString:@"shortforge://library"] &&
                ![arg isEqualToString:@"shortforge://library/"]) return 2;
            return runDesktop(arg, YES) ? 0 : 1;
        }
        NSApplication *app = [NSApplication sharedApplication];
        __attribute__((objc_precise_lifetime)) ShortForgeDelegate *delegate = [ShortForgeDelegate new];
        [app setDelegate:delegate];
        [app run];
        // The delegate property is weak. Keep it owned through the run loop.
        return 0;
    }
}
