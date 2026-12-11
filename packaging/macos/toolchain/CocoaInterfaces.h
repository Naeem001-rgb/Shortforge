// Public selectors used by the launcher. Native macOS builds include Apple's
// AppKit headers. These minimal declarations also permit an LLVM build on Linux.
#if defined(__arm64__)
typedef _Bool BOOL;
#else
typedef signed char BOOL;
#endif
#define YES ((BOOL)1)
#define NO ((BOOL)0)
#define nil ((id)0)
#define NULL ((void *)0)
typedef unsigned long NSUInteger;
typedef long NSInteger;
extern int setenv(const char *, const char *, int);
extern int strncmp(const char *, const char *, unsigned long);
@class NSString, NSArray, NSURL, NSMenu, NSMenuItem, NSError, NSNotification, NSApplication;
@protocol NSApplicationDelegate @end
__attribute__((objc_root_class))
@interface NSObject
+ (instancetype)new;
+ (instancetype)alloc;
- (void)performSelector:(SEL)selector withObject:(id)argument afterDelay:(double)delay;
@end
@interface NSString : NSObject
+ (instancetype)stringWithUTF8String:(const char *)value;
- (instancetype)stringByAppendingPathComponent:(NSString *)component;
- (BOOL)isEqualToString:(NSString *)other;
- (const char *)fileSystemRepresentation;
@end
@interface NSArray<__covariant ObjectType> : NSObject
+ (instancetype)arrayWithObjects:(id)first, ...;
- (BOOL)containsObject:(id)value;
- (ObjectType)objectAtIndex:(NSUInteger)index;
- (NSUInteger)count;
@end
@interface NSURL : NSObject
+ (instancetype)fileURLWithPath:(NSString *)path;
- (instancetype)URLByAppendingPathComponent:(NSString *)path;
- (NSString *)absoluteString;
@end
@interface NSBundle : NSObject
+ (instancetype)mainBundle;
- (NSString *)bundlePath;
- (NSString *)executablePath;
- (NSURL *)resourceURL;
@end
@interface NSError : NSObject
- (NSString *)localizedDescription;
@end
@interface NSTask : NSObject
- (void)setExecutableURL:(NSURL *)url;
- (void)setCurrentDirectoryURL:(NSURL *)url;
- (void)setArguments:(NSArray *)arguments;
- (BOOL)launchAndReturnError:(NSError **)error;
- (void)waitUntilExit;
- (int)terminationStatus;
@end
@interface NSAlert : NSObject
- (void)setMessageText:(NSString *)text;
- (void)setInformativeText:(NSString *)text;
- (NSInteger)runModal;
@end
@interface NSMenu : NSObject
- (instancetype)initWithTitle:(NSString *)title;
- (NSMenuItem *)addItemWithTitle:(NSString *)title action:(SEL)action keyEquivalent:(NSString *)key;
- (void)addItem:(NSMenuItem *)item;
@end
@interface NSMenuItem : NSObject
+ (instancetype)separatorItem;
- (void)setSubmenu:(NSMenu *)menu;
- (void)setTarget:(id)target;
@end
@interface NSApplication : NSObject
+ (instancetype)sharedApplication;
- (void)setMainMenu:(NSMenu *)menu;
- (void)setDelegate:(id<NSApplicationDelegate>)object;
- (void)terminate:(id)sender;
- (void)run;
@end
