import SwiftUI

struct RootView: View {
    @EnvironmentObject private var state: AppState
    @State private var linkError: String?

    var body: some View {
        NavigationStack {
            if state.session == nil { LoginView() } else { HomeView() }
        }
        .onOpenURL { url in
            // QR code scanned with the Camera app.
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
                Button {
                    scanning = true
                } label: {
                    Label("Scan pairing QR code", systemImage: "qrcode.viewfinder")
                }
            } footer: {
                Text("In Home Assistant open the Assist Call device, press \"New pairing code\" and scan the QR code. No password needed.")
            }

            Section("Or sign in with your Home Assistant account") {
                TextField("Server URL", text: $serverText)
                    .keyboardType(.URL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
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
        .navigationTitle("Assist Call")
        .sheet(isPresented: $scanning) {
            QRScannerSheet { text in
                scanning = false
                Task {
                    do { try await state.pair(using: text) }
                    catch { self.error = error.localizedDescription }
                }
            }
        }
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
            let contentType: UITextContentType? =
                field.name == "username" ? .username : field.name == "code" ? .oneTimeCode : nil
            TextField(field.label, text: binding)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .textContentType(contentType)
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
