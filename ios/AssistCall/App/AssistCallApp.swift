import SwiftUI

#if os(macOS)
import AppKit
import UserNotifications

final class AppDelegate: NSObject, NSApplicationDelegate {
    func applicationDidFinishLaunching(_ notification: Notification) {
        // Must be set before the app finishes launching for a notification
        // action (Answer) that launched the app to be delivered.
        UNUserNotificationCenter.current().delegate = CallManager.shared
        CallManager.shared.registerCategories()
        PushManager.shared.start()
    }

    func application(_ application: NSApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        PushManager.shared.didRegister(deviceToken: deviceToken)
    }

    func application(_ application: NSApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        PushManager.shared.didFailToRegister(error)
    }
}
#else
import UIKit

final class AppDelegate: NSObject, UIApplicationDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        // Both must exist before a VoIP push is delivered to a relaunched app.
        _ = CallManager.shared
        PushManager.shared.start()
        return true
    }
}
#endif

@main
struct AssistCallApp: App {
    #if os(macOS)
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    #else
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    #endif
    @StateObject private var state = AppState()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        mainWindow
        #if os(macOS)
        // Native Mac call window (macOS has no CallKit call screen).
        Window("Call", id: CallWindowID.value) {
            MacCallView()
                .environmentObject(CallManager.shared)
        }
        .windowResizability(.contentSize)
        .defaultPosition(.topTrailing)
        #endif
    }

    private var mainWindow: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(state)
                .environmentObject(CallManager.shared)
                #if os(macOS)
                .frame(minWidth: 420, minHeight: 520)
                #endif
        }
        .onChange(of: scenePhase) { _, phase in
            // Keep the push token and device name fresh in Home Assistant.
            if phase == .active { Task { await state.register() } }
        }
        #if os(macOS)
        .defaultSize(width: 460, height: 640)
        #endif
    }
}

#if os(macOS)
enum CallWindowID {
    static let value = "call"
}
#endif
