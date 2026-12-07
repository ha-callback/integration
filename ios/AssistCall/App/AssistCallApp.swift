import SwiftUI
import UIKit

final class AppDelegate: NSObject, UIApplicationDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        // Both must exist before a VoIP push is delivered to a relaunched app.
        _ = CallManager.shared
        VoIPPushManager.shared.start()
        return true
    }
}

@main
struct AssistCallApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    @StateObject private var state = AppState()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            RootView()
                .environmentObject(state)
                .environmentObject(CallManager.shared)
        }
        .onChange(of: scenePhase) { _, phase in
            // Keep the push token and device name fresh in Home Assistant.
            if phase == .active { Task { await state.register() } }
        }
    }
}
