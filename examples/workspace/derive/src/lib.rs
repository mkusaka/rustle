use proc_macro::TokenStream;

#[proc_macro]
pub fn input(_: TokenStream) -> TokenStream {
    "41u8".parse().unwrap()
}
