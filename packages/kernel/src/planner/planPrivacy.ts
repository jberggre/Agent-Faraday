// Privacy of a plan is decided here, in code. The model can only turn it on, never off.

export function decidePrivate(source: { chatPrivate: boolean; modelSaysPrivate: boolean | undefined }): boolean {
  return source.chatPrivate || source.modelSaysPrivate === true;
}
