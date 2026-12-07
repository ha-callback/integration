import SwiftUI

struct RootView: View {
    @EnvironmentObject private var state: AppState
    @State private var linkError: String?
    #if os(macOS)
    @EnvironmentObject private var calls: CallManager
    @Environment(\.openWindow) private var openWindow
    #endif

    var body: some View {
        NavigationStack {
            if state.session == nil { LoginView() } else { HomeView() }
        }
        #if os(macOS)
        .onAppear { calls.openCallWindow = { openWindow(id: CallWindowID.value) } }
        #endif
        .onOpenURL { url in
            // QR code scanned with the Camera app, or the link in Home
            // Assistant's pairing notification opened on this device.
            Task {
                do { try await state.pair(using: url.absoluteString) }
                catch { linkError = error.localizedDescription }
            }
        }
        .alert("Could not pair", isPresented: Binding(
            get: { linkError != nil }, set: { if !$0 { linkError = nil } }
        )) {
            Button("OK") { linkError = nil }
        } message: { Text(linkError ?? "") }
    }
}

struct LoginView: View {
    @EnvironmentObject private var state: AppState

    @State private var serverText = "http://homeassistant.local:8123"
    @State private var baseURL: URL?
    @State private var flowID: String?
    @State private var fields: [LoginField] = []
    @State private var values: [String: String] = [:]
    @State private var error: String?
    @State private var busy = false
    @State private var scanning = false

    var body: some View {
        Form {
            Section {
                #if os(iOS)
                Button {
                    scanning = true
                } label: {
                    Label("Scan pairing QR code", systemImage: "qrcode.viewfinder")
                }
                #endif
                PasteButton(payloadType: String.self) { strings in
                    guard let link = strings.first else { return }
                    Task { @MainActor in await pair(link.trimmingCharacters(in: .whitespacesAndNewlines)) }
                }
            } header: {
                Text("Pair without a password")
            } footer: {
                Text(pairingHelp)
            }

            Section("Or sign in with your Home Assistant account") {
                TextField("Server URL", text: $serverText)
                    .urlEntry()
                    .disabled(flowID != nil)

                ForEach(fields) { field in
                    fieldView(field)
                }

                if let error {
                    Text(error).foregroundStyle(.red)
                }

                Button(flowID == nil ? "Continue" : "Sign in") {
                    Task { await next() }
                }
                .disabled(busy)

                if flowID != nil {
                    Button("Start over", role: .cancel) { reset() }
                }
            }
        }
        .formStyle(.grouped)
        .navigationTitle("Assist Call")
        #if os(iOS)
        .sheet(isPresented: $scanning) {
            QRScannerSheet { text in
                scanning = false
                Task {
                    do { try await state.pair(using: text) }
                    catch { self.error = error.localizedDescription }
                }
            }
        }
        #endif
    }

    private var pairingHelp: String {
        #if os(iOS)
        return "In Home Assistant open the Assist Call device, press \"New pairing code\" and scan the QR code. No password needed."
        #else
        return "In Home Assistant open the Assist Call device and press \"New pairing code\". Open the link in the notification that appears on this device, or copy it and paste it here."
        #endif
    }

    private func pair(_ link: String) async {
        do { try await state.pair(using: link) }
        catch { self.error = error.localizedDescription }
    }

    @ViewBuilder
    private func fieldView(_ field: LoginField) -> some View {
        let binding = Binding(
            get: { values[field.name] ?? field.options.first?.value ?? "" },
            set: { values[field.name] = $0 }
        )
        if !field.options.isEmpty {
            Picker(field.label, selection: binding) {
                ForEach(field.options.indices, id: \.self) { i in
                    Text(field.options[i].label).tag(field.options[i].value)
                }
            }
        } else if field.isSecret {
            SecureField(field.label, text: binding).textContentType(.password)
        } else {
            TextField(field.label, text: binding)
                .loginEntry(field.name)
        }
    }

    private func reset() {
        flowID = nil
        fields = []
        values = [:]
        error = nil
    }

    private func next() async {
        busy = true
        defer { busy = false }
        error = nil
        do {
            let step: LoginStep
            if let flowID, let baseURL {
                var submitted = values
                for field in fields where submitted[field.name] == nil {
                    submitted[field.name] = field.options.first?.value ?? ""
                }
                step = try await LoginAPI.submit(baseURL: baseURL, flowID: flowID, values: submitted)
            } else {
                guard let url = LoginAPI.normalize(serverText) else {
                    error = "Enter your Home Assistant URL"
                    return
                }
                baseURL = url
                step = try await LoginAPI.start(baseURL: url)
            }
            switch step {
            case let .form(id, newFields, message):
                if newFields != fields { values = [:] }
                flowID = id
                fields = newFields
                error = message
            case let .done(session):
                await state.signedIn(session)
            }
        } catch {
            self.error = error.localizedDescription
        }
    }
}

// Keyboard / autofill hints differ per platform (macOS has no keyboard types).
private extension View {
    @ViewBuilder
    func urlEntry() -> some View {
        #if os(macOS)
        self.autocorrectionDisabled()
        #else
        self.keyboardType(.URL)
            .textInputAutocapitalization(.never)
            .autocorrectionDisabled()
        #endif
    }

    @ViewBuilder
    func loginEntry(_ name: String) -> some View {
        #if os(macOS)
        let type: NSTextContentType? = name == "username" ? .username : name == "code" ? .oneTimeCode : nil
        self.autocorrectionDisabled().textContentType(type)
        #else
        let type: UITextContentType? = name == "username" ? .username : name == "code" ? .oneTimeCode : nil
        self.textInputAutocapitalization(.never).autocorrectionDisabled().textContentType(type)
        #endif
    }
}
